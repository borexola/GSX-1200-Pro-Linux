-- Sennheiser/EPOS GSX 1200 Pro: the desktop never makes the amp louder by itself
--
-- SPDX-License-Identifier: MIT
-- Installed by GsxDriver, removed by its uninstall.sh.
--
-- WirePlumber keeps its own saved volume per output and applies it when the
-- amp appears.  For this amp that can be louder than what it plays at:
--   * a ring turn is not saved until the volume was once set on the desktop
--   * a volume saved with the kernel's own driver means another loudness
--   * an output that was never used starts at 40 %
-- The amp's own volume is what counts here.  When WirePlumber is about to apply
-- its saved volume, this hook puts in
--   * after unplugging, or a switch between 7.1 and 2.0 HD: the last volume
--   * the first time after login: the amp's volume, or the saved one if lower
-- Every other device, and the chat output and microphone, are left alone.

cutils = require ("common-utils")
devinfo = require ("device-info-cache")
log = Log.open_topic ("s-gsx1200")

ROUTE = "virtual-surround-7"    -- the output with the ring (mixer path of PipeWire)

last = {}       -- device name -> { volume, mute } as last seen
restored = {}   -- device name -> serial of the device whose volume was put in

function is_this_amp (device)
  local p = device.properties
  return p ["device.api"] == "alsa" and p ["device.vendor.id"] == "0x1395" and
      p ["device.product.id"] == "0x00a1"
end

-- The amp has one volume for all channels, so all values are the same.  Where
-- they are not (a volume saved with another set-up), the lowest one counts: a
-- channel that a mixer file leaves out is always reported as 100 %.
function quietest (values)
  local min = nil
  for _, v in ipairs (values or {}) do
    if type (v) == "number" and (min == nil or v < min) then
      min = v
    end
  end
  return min
end

-- volume and mute the amp has right now
function current (device)
  for p in device:iterate_params ("Route") do
    local route = cutils.parseParam (p, "Route")
    if route and route.name == ROUTE and route.direction == "Output" and route.props then
      local props = route.props.properties
      return quietest (props.channelVolumes), props.mute == true
    end
  end
end

-- The login screen has a session of its own.  It must leave the amp as it is.
function is_login_screen ()
  local user = (Core.get_info () or {}).user_name or ""
  return user:match ("^gdm") or user:match ("^sddm") or user:match ("^lightdm")
end

SimpleEventHook {
  name = "device/gsx1200-volume",
  after = { "device/find-stored-routes", "device/find-best-routes", "device/apply-route-props" },
  before = "device/apply-routes",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "select-routes" },
    },
  },
  execute = function (event)
    local device = event:get_subject ()
    local selected = event:get_data ("selected-routes")
    if not selected or not is_this_amp (device) then
      return
    end
    local dev_info = devinfo:get_device_info (device)
    if not dev_info then
      return
    end

    local rest = {}
    for device_id, json in pairs (selected) do
      local route = Json.Raw (json):parse ()
      local info = devinfo.find_route_info (dev_info, route, false)

      if not info or info.name ~= ROUTE or info.direction ~= "Output" then
        rest [device_id] = json
        goto next_route
      end

      local greeter = is_login_screen ()
      local props = nil
      local volume, mute = current (device)
      -- At first the output is only switched on, without touching its volume.
      -- That makes the amp's volume known and brings us here once more.
      if volume then
        local known = last [dev_info.name]
        if known then
          volume, mute = known.volume, known.mute
        elseif not greeter and route.props then
          volume = math.min (volume, quietest (route.props.channelVolumes) or volume)
          mute = mute or route.props.mute == true
        end
        log:info (device, string.format ("volume %f, mute %s", volume, tostring (mute)))
        last [dev_info.name] = { volume = volume, mute = mute }
        restored [dev_info.name] = device.properties ["object.serial"]
        props = Pod.Object {
          "Spa:Pod:Object:Param:Props", "Route",
          mute = mute,
          channelVolumes = Pod.Array { "Spa:Float", volume },
        }
      end
      device:set_param ("Route", Pod.Object {
        "Spa:Pod:Object:Param:Route", "Route",
        index = info.index,
        device = tonumber (device_id),
        props = props,
        -- from now on WirePlumber saves ring turns as well
        save = volume ~= nil and not greeter,
      })

      ::next_route::
    end
    event:set_data ("selected-routes", rest)
  end
}:register ()

SimpleEventHook {
  name = "device/gsx1200-remember",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "device-params-changed" },
      Constraint { "event.subject.param-id", "=", "Route" },
    },
  },
  execute = function (event)
    local device = event:get_subject ()
    if not is_this_amp (device) then
      return
    end
    -- until its volume was put in, a new amp only shows where it started
    local name = device.properties ["device.name"]
    if name and restored [name] == device.properties ["object.serial"] then
      local volume, mute = current (device)
      if volume then
        last [name] = { volume = volume, mute = mute }
      end
    end
  end
}:register ()
