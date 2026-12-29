-- Sennheiser/EPOS GSX 1200 Pro: the volume of the amp belongs to the amp
--
-- SPDX-License-Identifier: MIT
-- Installed by GSX-1200-Pro-Linux, removed by its uninstall.sh.
--
-- WirePlumber keeps a volume of its own for every output, and sends it when the
-- output appears.  For this amp that can be louder than what it plays at: the
-- ring was turned since, the volume was saved with another driver, or there is
-- none yet and WirePlumber takes 40 %.  The driver keeps the volume when the amp
-- is unplugged, so there is nothing to send: this takes the main output out of
-- what WirePlumber is about to set.  The volume then only goes from the amp to
-- the desktop, unless a person or a program changes it.
--
-- WirePlumber should still remember the volume, for the day the kernel's own driver
-- has the amp again (after uninstalling, or a kernel update without our module).
-- By itself it only saves what is set on the desktop, not what is turned at the
-- ring, and would then set a volume from long ago.  So the output is marked as "to
-- be saved".  PipeWire only notes that (acp_device_set_port() for an output that is
-- in use already), it sends nothing to the amp.
--
-- There is no volume in this script on purpose.  Whatever it knew could be old.
-- Every other device, and the chat output and the microphone, are left alone.

devinfo = require ("device-info-cache")

-- Our driver only ever drives this amp.  With the kernel's own driver, which
-- does not keep the volume, WirePlumber does its work as always.
DRIVER = "snd_usb_gsx1200"
ROUTE = "virtual-surround-7"    -- the output with the ring (mixer path of PipeWire)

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
    local p = device.properties
    if not selected or p ["alsa.driver_name"] ~= DRIVER then
      return
    end

    local dev_info = devinfo:get_device_info (device)
    local rest = {}
    for device_id, json in pairs (selected) do
      local info = dev_info and devinfo.find_route_info (dev_info, Json.Raw (json):parse (), false)
      if info and info.name ~= ROUTE then
        rest [device_id] = json
      elseif info then
        device:set_param ("Route", Pod.Object {
          "Spa:Pod:Object:Param:Route", "Route",
          index = info.index,
          device = tonumber (device_id),
          save = true,
        })
      end
    end
    event:set_data ("selected-routes", rest)
  end
}:register ()
