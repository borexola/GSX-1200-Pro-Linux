# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the real cache workaround with delayed WirePlumber answers."""
import ctypes as c
import ctypes.util
import json
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("GSX_REFRESH_SOURCE", ROOT / "system/gsx1200-refresh.lua"))
STUB = r"""
package.preload["common-utils"] = function()
  return {parseParam = function(p) return p end}
end
Log = {open_topic = function() return {notice = function() end} end}
Interest = function(value) return value end
Constraint, EventInterest = Interest, Interest
Pod = {Object = Interest}
Feature = {Proxy = {BOUND = 1}}
saved_markers, saves, save_ok = {}, 0, true
State = function()
  return {
    load = function() return saved_markers end,
    save = function(_, values)
      if not save_ok then return false end
      saved_markers = {}
      for k, v in pairs(values) do saved_markers[k] = v end
      saves = saves + 1
      return true
    end,
  }
end
ObjectManager = function()
  return {connect = function(self, signal, fn) self[signal] = fn end,
          activate = function() end}
end
SimpleEventHook = function(spec)
  return {register = function() refresh_hook = spec end}
end
function iter(list)
  local i = 0
  return function() i = i + 1; return list[i] end
end
function routes(offset)
  return {{name = "analog-chat-input", index = 1, device = 2,
           props = {properties = {latencyOffsetNsec = offset}}}}
end
function make_device(offset, property, serial)
  local d = {
    ["bound-id"] = 1, offset = offset, writes = {},
    properties = {["device.vendor.id"] = "0x1395",
                  ["device.product.id"] = "0x00a1", ["gsx1200.refresh"] = property,
                  ["device.name"] = "alsa_card.gsx-test", ["device.serial"] = serial},
    connect = function(self, signal, callback) self[signal] = callback end,
    get_active_features = function() return 1 end,
  }
  function d:iterate_params(param)
    if param == "EnumRoute" then
      return iter({{name = "analog-chat-input", index = 1, devices = {2}}})
    elseif param == "Profile" then
      return iter({self.profile or {classes = {{"card.profile.devices", {2}}}}})
    end
    return iter(routes(self.offset))
  end
  function d:set_param(param, value)
    assert(param == "Route", "the refresh must not change a volume")
    table.insert(self.writes, value)
  end
  function d:enum_params(param, callback)
    if param == "Profile" then
      callback({iterate = function()
        return iter({{classes = {{"card.profile.devices", {2}}}}})
      end})
    else
      self.pending = callback
    end
  end
  function d:answer(offset)
    local callback = self.pending
    self.pending = nil
    callback({iterate = function() return iter(routes(offset)) end})
  end
  devices["object-added"](devices, d)
  return d, amps[1]
end
"""


class Refresh(unittest.TestCase):
    def run_lua(self, body):
        library = ctypes.util.find_library("lua5.4")
        if not library:
            self.skipTest("Lua 5.4 shared library is unavailable")
        lua = c.CDLL(library)
        lua.luaL_newstate.restype = c.c_void_p
        lua.luaL_openlibs.argtypes = [c.c_void_p]
        lua.luaL_loadstring.argtypes = [c.c_void_p, c.c_char_p]
        lua.lua_pcallk.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_ssize_t, c.c_void_p]
        lua.lua_tolstring.argtypes = [c.c_void_p, c.c_int, c.c_void_p]
        lua.lua_tolstring.restype = c.c_char_p
        lua.lua_close.argtypes = [c.c_void_p]
        state = lua.luaL_newstate()
        self.assertTrue(state)
        try:
            lua.luaL_openlibs(state)
            source = STUB + "\ndofile(" + json.dumps(str(SCRIPT)) + ")\n" + body
            rc = lua.luaL_loadstring(state, source.encode())
            if not rc:
                rc = lua.lua_pcallk(state, 0, 0, 0, 0, None)
            error = lua.lua_tolstring(state, -1, None) if rc else None
            self.assertEqual(rc, 0, error.decode() if error else "")
        finally:
            lua.lua_close(state)

    def test_stale_own_marker_does_not_disable_recovery(self):
        self.run_lua("""
local d, amp = make_device(0)
ask_again(d, amp)
d.offset = 1
d:answer(1)
ask_again(d, amp)
assert(#d.writes == 2)
-- PipeWire returns its previous cached marker while the second write is pending.
d:answer(1)
assert(not amp.disabled, "an old marker written by us is not custom latency")
assert(#d.writes == 3, "a stale answer must trigger another refresh")
d.offset = 3
d:answer(3)
assert(not amp.asking and not amp.disabled)
""")

    def test_custom_latency_and_opt_out_are_preserved(self):
        self.run_lua("""
for _, property in ipairs({false, "false"}) do
  amps[1] = nil
  local d, amp = make_device(0, property)
  assert(amp == nil and #d.writes == 0)
end
for _, offset in ipairs({25000000, -15000000, 10}) do
  local d, amp = make_device(offset)
  ask_again(d, amp)
  assert(amp.disabled and #d.writes == 0)
end
local d, amp = make_device(0)
ask_again(d, amp)
assert(d.writes[1].save == false)
d.offset = 25000000
d:answer(0)
assert(amp.disabled and #d.writes == 1)
""")

    def test_stale_answers_stop_at_the_retry_budget(self):
        self.run_lua("""
local d, amp = make_device(0)
ask_again(d, amp)
for _ = 1, 10 do
  if d.pending then d:answer(0) end
end
assert(not d.pending and not amp.asking and not amp.disabled)
assert(#d.writes == TRIES + 1)
""")

    def test_marker_history_is_bounded_and_reused(self):
        self.run_lua("""
local d, amp = make_device(0)
for _ = 1, 1010 do
  ask_again(d, amp)
  assert(not amp.disabled)
  d.offset = d.writes[#d.writes].props.latencyOffsetNsec
  d:answer(d.offset)
end
assert(#d.writes == 1010 and amp.number == 10)
local count = 0
for _ in pairs(amp.markers) do count = count + 1 end
assert(count == 1000)
-- A much older response is still recognized after the marker counter wraps.
d.offset = 999
ask_again(d, amp)
assert(not amp.disabled and #d.writes == 1011)
""")

    def test_overlapping_route_notifications_share_the_retry_budget(self):
        self.run_lua("""
local d, amp = make_device(0)
d.profile = {classes = {{"card.profile.devices", {99}}}}
local stopped = 0
local event = {
  get_subject = function() return d end,
  stop_processing = function() stopped = stopped + 1 end,
}
ask_again(d, amp)
for _ = 1, 20 do
  if d.pending then
    refresh_hook.execute(event)
    d:answer(0)
  end
end
assert(stopped > 0, "exercise the real overlapping route hook")
assert(#d.writes == TRIES + 1, "coalesced hooks must not bypass the retry bound")
assert(not d.pending and not amp.asking)
""")

    def test_identified_amp_keeps_marker_provenance_after_replug_and_restart(self):
        self.run_lua("""
local d, amp = make_device(0, nil, "amp-A")
ask_again(d, amp)
d.offset = 1
d:answer(1)
devices["object-removed"](devices, d)
local replacement, next_amp = make_device(1, nil, "amp-A")
ask_again(replacement, next_amp)
assert(not next_amp.disabled and #replacement.writes == 1)
assert(replacement.writes[1].props.latencyOffsetNsec == 2)
-- A new Lua script instance loads the provenance, just as a service restart.
""" + "\ndofile(" + json.dumps(str(SCRIPT)) + ")\n" + """
local restarted, after_restart = make_device(2, nil, "amp-A")
ask_again(restarted, after_restart)
assert(not after_restart.disabled and #restarted.writes == 1)
assert(restarted.writes[1].props.latencyOffsetNsec == 3)
local other, foreign = make_device(2, nil, "amp-B")
ask_again(other, foreign)
assert(foreign.disabled and #other.writes == 0)
""")

    def test_failed_provenance_save_does_not_write_a_marker(self):
        self.run_lua("""
save_ok = false
local d, amp = make_device(0, nil, "amp-A")
ask_again(d, amp)
assert(amp.disabled and #d.writes == 0 and next(saved_markers) == nil)
""")

    def test_persistent_history_stops_writing_after_marker_wrap(self):
        self.run_lua("""
local d, amp = make_device(0, nil, "amp-A")
for _ = 1, 1010 do
  ask_again(d, amp)
  d.offset = d.writes[#d.writes].props.latencyOffsetNsec
  d:answer(d.offset)
end
assert(saves == 1000 and #d.writes == 1010)
assert(tonumber(saved_markers[amp.identity]) == 1000)
""")

    def test_refresh_waits_for_profile_validation_before_changing_marker(self):
        self.run_lua("""
local d, amp = make_device(0)
d.profile = {classes = {{"card.profile.devices", {99}}}}
local ordinary_enum = d.enum_params
local profile_reply
function d:enum_params(param, callback)
  if param == "Profile" then profile_reply = callback
  else ordinary_enum(self, param, callback) end
end
local corrected = 0
choose_again = function() corrected = corrected + 1 end
ask_again(d, amp)
d.offset = 1
d:answer(1)
assert(profile_reply)
-- An unrelated client/route event while Profile enumeration is pending.
ask_again(d, amp)
assert(#d.writes == 1, "do not invalidate the in-flight profile proof")
profile_reply({iterate = function()
  return iter({{classes = {{"card.profile.devices", {99}}}}})
end})
d:answer(1)
assert(corrected == 1, "stable fresh routes must correct the stale profile")
assert(#d.writes == 2, "coalesced refresh runs after profile verification")
""")

    def test_profile_change_during_refresh_is_not_lost_when_marker_arrives(self):
        self.run_lua("""
local d, amp = make_device(0)
devices.iterate = function() return iter({d}) end
ask_again(d, amp)
-- A short-lived setter changes Profile before our outstanding marker ack.
d["params-changed"](d, "Profile")
d.offset = 1
d["params-changed"](d, "Route")
d:answer(1)
-- The same cached marker can be present in the setter's stale Route reply.
clients["object-removed"](clients)
d:answer(1)
assert(#d.writes == 2, "the client exit must refresh the intervening profile change")
""")

    def test_marker_ack_without_other_changes_does_not_refresh_on_client_exit(self):
        self.run_lua("""
local d, amp = make_device(0)
devices.iterate = function() return iter({d}) end
ask_again(d, amp)
d.offset = 1
d["params-changed"](d, "Route")
d:answer(1)
for _ = 1, 20 do
  clients["object-removed"](clients)
  d:answer(1)
end
assert(#d.writes == 1, "unrelated client exits must not keep writing markers")
""")

    def test_fresh_profile_reply_does_not_hide_a_stale_cached_profile(self):
        self.run_lua("""
local off = {name="off", index=0, classes={}}
local right = {name="surround", index=1, classes={{"card.profile.devices", {2}}}}
local wrong = {name="stereo", index=2, classes={{"card.profile.devices", {99}}}}
for _, scenario in ipairs({"stale", "caught-up", "newer-switch"}) do
  local d, amp = make_device(0)
  local ordinary = d.iterate_params
  local pending, writes = {}, {}
  d.cached = wrong
  function d:iterate_params(kind)
    if kind == "Profile" then return iter({self.cached}) end
    if kind == "EnumProfile" then return iter({off, right, wrong}) end
    return ordinary(self, kind)
  end
  function d:enum_params(kind, callback)
    table.insert(pending, {kind, callback})
  end
  local write = d.set_param
  function d:set_param(kind, pod)
    if kind == "Profile" then table.insert(writes, pod)
    else write(self, kind, pod) end
  end
  local function reply(kind, data)
    local entry = assert(table.remove(pending, 1), "missing " .. kind .. " confirmation")
    assert(entry[1] == kind)
    entry[2]({iterate=function() return iter(data) end})
  end
  ask_again(d, amp)
  d.offset = 1
  reply("Route", routes(1))
  reply("Profile", {right})
  assert(amp.asking, "cached stale profile still blocks restoration")
  if scenario == "caught-up" then d.cached = right end
  if scenario == "newer-switch" then
    -- A newer selection arrives before the already queued old confirmation.
    d["params-changed"](d, "Profile")
  end
  reply("Route", routes(1))
  if scenario == "newer-switch" then
    assert(#writes == 0, "old confirmation must never overwrite a newer mode")
    assert(#d.writes == 2, "retry the superseded proof with a fresh marker")
  elseif scenario == "caught-up" then
    assert(#writes == 0, "do not reselect a profile whose cache has caught up")
  else
    assert(#writes == 2 and writes[1].index == 0 and not writes[1].save)
    assert(writes[2].index == 1 and writes[2].save)
  end
  assert(amp.asking == (scenario == "newer-switch"))
end
""")


if __name__ == "__main__":
    unittest.main()
