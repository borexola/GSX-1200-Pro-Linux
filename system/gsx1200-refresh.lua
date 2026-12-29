-- Sennheiser/EPOS GSX 1200 Pro: works around a mistake in PipeWire (seen in 1.6.2)
--
-- SPDX-License-Identifier: MIT
-- Installed by GSX-1200-Pro-Linux, removed by its uninstall.sh.
--
-- PipeWire keeps a copy of what a sound card last said about its volumes and its
-- profile.  When something changes it asks again.  If the program that asked
-- exits before the answer is there, as wpctl and pactl do, PipeWire takes the
-- old copy for the new answer (impl-device.c: resource_destroy() calls
-- remove_busy_resource(), which marks the copy valid).  Every program then sees
-- the volume, or the choice between 7.1 and 2.0 HD, from before the change, and
-- after such a switch WirePlumber leaves chat and microphone at 100 %.
--
-- What this script does about it, for this amp only:
--   * When a program has left after a change, it has PipeWire ask again.  For
--     that it writes 1 to 1000 nanoseconds to an otherwise unconfigured microphone
--     latency offset. An answer with that
--     number in it is new; without it, it is an old copy.
--   * When the profile in use is not the one PipeWire shows, it is chosen again.
-- It never touches a volume.  The amp is not louder without it, but the numbers
-- on the desktop can be old until the next change.
-- A custom microphone offset takes precedence: disable this workaround with
-- the device property gsx1200.refresh = false BEFORE setting a live offset.
-- Already visible custom offsets also disable it automatically. A stale cache
-- cannot reliably reveal a concurrent external write, so the explicit opt-out
-- is required for live latency adjustment. Marker writes are not saved.

cutils = require ("common-utils")
log = Log.open_topic ("s-gsx1200")

MIC = "analog-chat-input"
TRIES = 5       -- in a row, then leave it alone

devices = ObjectManager {
  Interest { type = "device", Constraint { "device.api", "=", "alsa" } }
}
clients = ObjectManager { Interest { type = "client" } }

amps = {}       -- object id -> what is known about it
-- WirePlumber may later save a marker along with an ordinary microphone-volume
-- change, even though our marker write uses save=false. Retain its provenance
-- across device replacement and service restart, separately from route settings.
marker_state = State ("gsx1200-refresh-markers")
marker_owners = {}
for key, value in pairs (marker_state:load ()) do
  local high = tonumber (value)
  if type (key) == "string" and #key <= 1024 and high and
      high >= 1 and high <= 1000 and high % 1 == 0 then
    local n = 0
    for _ in pairs (marker_owners) do n = n + 1 end
    if n < 64 then marker_owners [key] = tostring (high) end
  end
end

function marker_identity (properties)
  local name, serial = properties ["device.name"], properties ["device.serial"]
  if type (name) == "string" and name ~= "" and type (serial) == "string" and serial ~= "" then
    local key = name .. "|" .. serial
    if #key <= 1024 then return key end
  end
end

function remember_marker (device, amp, number)
  if amp.identity and number > (tonumber (marker_owners [amp.identity]) or 0) then
    local n = 0
    for _ in pairs (marker_owners) do n = n + 1 end
    if not marker_owners [amp.identity] and n >= 64 then
      log:notice (device, "GSX marker history is full; cache workaround disabled")
      amp.disabled = true
      return false
    end
    local old = marker_owners [amp.identity]
    marker_owners [amp.identity] = tostring (number)
    -- Save provenance before the value can enter the route state. At most
    -- 1000 writes per amp, ever; wrapping and idle operation write nothing.
    if not marker_state:save (marker_owners) then
      marker_owners [amp.identity] = old
      amp.disabled = true
      log:notice (device, "Could not save GSX marker history; cache workaround disabled")
      return false
    end
  end
  amp.markers [number] = true
  return true
end

function is_alive (device)
  return (device:get_active_features () & Feature.Proxy.BOUND) ~= 0
end

-- parsed ("Route", device:iterate_params ("Route"))
function parsed (id, ...)
  local found = {}
  for p in ... do
    local value = cutils.parseParam (p, id)
    if value then
      table.insert (found, value)
    end
  end
  return found
end

-- the numbers of the outputs and inputs a profile switches on
function devices_of (profile)
  local found, n = {}, 0
  for _, class in ipairs (type (profile.classes) == "table" and profile.classes or {}) do
    for i = 1, type (class) == "table" and #class or 0 do
      if class [i] == "card.profile.devices" and type (class [i + 1]) == "table" then
        for _, id in ipairs (class [i + 1]) do
          found [id] = true
          n = n + 1
        end
      end
    end
  end
  return found, n
end

function fits (profile, routes)
  local ids, n = devices_of (profile)
  for _, route in ipairs (routes) do
    if not ids [route.device] then
      return false
    end
  end
  return n == #routes
end

function has_number (routes, number)
  for _, route in ipairs (routes) do
    if route.name == MIC then
      return route.props ~= nil and route.props.properties.latencyOffsetNsec == number
    end
  end
  return false
end

function same_devices (a, b)
  local ids = {}
  for _, route in ipairs (a) do
    ids [route.device] = true
  end
  for _, route in ipairs (b) do
    if not ids [route.device] then
      return false
    end
  end
  return #a == #b
end

function choose_again (device, routes)
  local off, right
  for _, profile in ipairs (parsed ("EnumProfile", device:iterate_params ("EnumProfile"))) do
    if profile.name == "off" then
      off = profile.index
    elseif fits (profile, routes) then
      right = right or profile.index
    end
  end
  if off and right then
    log:notice (device, "PipeWire shows an old profile, choosing it again")
    for _, index in ipairs ({ off, right }) do
      device:set_param ("Profile", Pod.Object {
        "Spa:Pod:Object:Param:Profile", "Profile",
        index = index,
        save = index == right,
      })
    end
  end
end

-- With routes that are known to be new: does PipeWire show the profile they belong
-- to?  If they are the same before and after it was asked for the profile, then
-- another profile cannot be right.
function check_profile (device, amp, before, done, epoch)
  local number = amp.number
  device:enum_params ("Profile", function (profiles, err)
    local profile = not err and parsed ("Profile", profiles:iterate ()) [1]
    local cached = parsed ("Profile", device:iterate_params ("Profile")) [1]
    if not profile or not is_alive (device) or amp.profile_epoch ~= epoch then
      done (false)
      return
    elseif fits (profile, before) and cached and fits (cached, before) then
      amp.choices = 0
      done (true)
      return
    end
    device:enum_params ("Route", function (it, err)
      local after = not err and is_alive (device) and parsed ("Route", it:iterate ()) or {}
      local stable = amp.profile_epoch == epoch and
          has_number (after, number) and same_devices (before, after)
      -- An enum reply may be fresh while iterate_params still returns the old
      -- Profile used by route restoration. Check that cache before declaring
      -- success, and let a cache that caught up avoid an unnecessary switch.
      local current = is_alive (device) and parsed ("Profile", device:iterate_params ("Profile")) [1]
      if stable and current and fits (current, after) then
        amp.choices = 0
      elseif stable and amp.choices < TRIES then
        amp.choices = amp.choices + 1
        choose_again (device, after)
      end
      done (stable)
    end)
  end)
end

-- Has PipeWire ask the card again, until the answer is a new one.  The question
-- at the end is only answered after the setting was changed.
function ask_again (device, amp)
  if amp.disabled then
    return
  end
  if amp.asking then
    amp.once_more = true
    return
  end
  local mic = nil
  for _, route in ipairs (parsed ("EnumRoute", device:iterate_params ("EnumRoute"))) do
    if route.name == MIC and route.devices then
      mic = route
    end
  end
  if not mic then
    return
  end
  for _, route in ipairs (parsed ("Route", device:iterate_params ("Route"))) do
    if route.name == MIC and route.props then
      local offset = route.props.properties.latencyOffsetNsec or 0
      -- The cache bug can return any earlier marker from this device session,
      -- not just the most recent one. Do not mistake our own stale answer for
      -- a user's latency setting and permanently disable recovery.
      if offset ~= 0 and not amp.markers [offset] then
        amp.disabled = true
        log:notice (device, "GSX cache workaround disabled to preserve microphone latency")
        return
      end
    end
  end

  amp.number = amp.number % 1000 + 1
  if not remember_marker (device, amp, amp.number) then return end
  local epoch = amp.profile_epoch
  -- Consume only changes preceding this request. A Profile event while its
  -- marker is pending must survive the acknowledgement of that marker.
  amp.changed = false
  amp.waiting, amp.asking, amp.once_more = true, true, false
  device:set_param ("Route", Pod.Object {
    "Spa:Pod:Object:Param:Route", "Route",
    index = mic.index,
    device = mic.devices [1],
    props = Pod.Object {
      "Spa:Pod:Object:Param:Props", "Route",
      latencyOffsetNsec = amp.number,
    },
    save = false,
  })
  device:enum_params ("Route", function (it, err)
    if err or not is_alive (device) then
      amp.asking = false
      return
    end
    local routes = parsed ("Route", it:iterate ())
    local fresh = amp.profile_epoch == epoch and has_number (routes, amp.number)
    -- Route notifications caused by our marker can arrive before this reply.
    -- Hold the single-flight guard through Profile AND its confirming Route
    -- query; otherwise our next marker invalidates the proof before it arrives.
    local function finish (verified)
      amp.asking = false
      if not is_alive (device) then return end
      if (amp.once_more or not verified) and amp.tries < TRIES then
        amp.tries = amp.tries + 1
        ask_again (device, amp)
      else
        amp.tries = 0
        if not verified then
          log:notice (device, "PipeWire keeps giving old answers")
        end
      end
    end
    if fresh then
      check_profile (device, amp, routes, finish, epoch)
    else
      finish (false)
    end
  end)
end

devices:connect ("object-added", function (_, device)
  local p = device.properties
  if p ["device.vendor.id"] ~= "0x1395" or p ["device.product.id"] ~= "0x00a1" then
    return
  end
  if p ["gsx1200.refresh"] == "false" or p ["gsx1200.refresh"] == false then
    return
  end
  local identity = marker_identity (p)
  local high = identity and tonumber (marker_owners [identity]) or 0
  local markers = {}
  for i = 1, high or 0 do markers [i] = true end
  local amp = {
    number = high or 0,   -- continue the sequence owned by this identified amp
    identity = identity,
    markers = markers,    -- issued for this amp; bounded by 1000 marker values
    waiting = false,      -- WirePlumber has not seen that number yet
    asking = false, once_more = false,
    changed = true,       -- something else changed since
    profile_epoch = 0,    -- a later selection invalidates queued route proof
    tries = 0, choices = 0,
  }
  amps [device ["bound-id"]] = amp
  device:connect ("params-changed", function (_, id)
    if id == "Profile" then amp.profile_epoch = amp.profile_epoch + 1 end
    if id == "Route" and amp.waiting and
        has_number (parsed ("Route", device:iterate_params ("Route")), amp.number) then
      amp.waiting = false
    elseif id == "Route" or id == "Profile" then
      amp.changed = true
    end
  end)
end)

devices:connect ("object-removed", function (_, device)
  amps [device ["bound-id"]] = nil
end)

-- A program has left.  Ask once first: the answer comes after WirePlumber has seen
-- all changes that were made before.  Without a change there is nothing to do;
-- otherwise a program that is started by every change would keep this going.
clients:connect ("object-removed", function ()
  for device in devices:iterate () do
    local amp = amps [device ["bound-id"]]
    if amp then
      device:enum_params ("Route", function (it, err)
        if err or not is_alive (device) then
          return
        end
        local is_new = amp.number == 0 or has_number (parsed ("Route", it:iterate ()), amp.number)
        if amp.changed or not is_new then
          ask_again (device, amp)
        end
      end)
    end
  end
end)

-- Outputs that do not belong to the profile shown: one of the two is old, and the
-- volumes of chat and microphone may be the 100 % they get from a new profile.
-- WirePlumber must not save those.
SimpleEventHook {
  name = "device/gsx1200-refresh",
  before = "device/store-or-restore-routes",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "device-params-changed" },
      Constraint { "event.subject.param-id", "=", "Route" },
    },
  },
  execute = function (event)
    local device = event:get_subject ()
    local amp = amps [device ["bound-id"]]
    if not amp or amp.disabled then
      return
    end
    local routes = parsed ("Route", device:iterate_params ("Route"))
    local profile = parsed ("Profile", device:iterate_params ("Profile")) [1]
    if #routes > 0 and profile and not fits (profile, routes) and amp.choices < TRIES then
      event:stop_processing ()
      ask_again (device, amp)
    end
  end
}:register ()

devices:activate ()
clients:activate ()
