# Camera parts and the viewer

This page lists the parts of the camera that its local protocol can read or set. For each part it says where the viewer shows it, or why it does not.

**Source.** The message names and fields come from the protocol definition in the vendor Android app (`res/raw/mipc_pdef`, about 130 request types). The login, live stream, snapshot and pan/tilt calls go through [mipc-camera-client](https://github.com/pan-maruda/mipc-camera-client-python). Every other call is sent by `src/mipc_local/session.py`.

**State.** *In use* means the part was in the viewer before this page and is used with this camera, an indoor 2016 IPC on a Grain Media GM8135-class chip. *Not tried* means the part was built from the protocol definition and has not run against this camera. If the camera refuses a call, the viewer shows the camera's own reason.

## In the viewer

| Part | Calls | Where | State |
|:--|:--|:--|:--|
| Sign-in | DH key exchange, login | Camera panel | in use |
| Live picture, main 1280x720 or the smaller stream | `ccm_play` | Picture, Watch | in use |
| Snapshot | `ccm_pic_get` | Snapshot, Save | in use |
| Pan and tilt, a step at a time | `ccm_ptz_ctl` | Arrow pad, arrow keys | in use |
| Stored pan/tilt positions | none: `ccm_curise_*` points read x 0, y 0 and `ccm_preset_pos_ctrl` is refused (#128). The viewer counts `ccm_ptz_ctl` steps from the corner instead | Go 1 to 4, Store (a menu with Find the corner and Calibrate), Patrol, the Step box. Kept on this PC | Corner found by count: turned down, the camera looks at a desk, where a pan does not show (#135). Calibrate finds the bottom stop, then the left and right stops at the highest tilt of the stored positions (half way up without positions would look at a plain ceiling on the owner's camera, where a pan does not show, #205). The ball camera has no mechanical top stop to find: the recording shows it stops turning about 183 steps up, on a plain ceiling where a step is hard to see, so tilt is counted up from the bottom with no upper limit, and its picture scale is learned on the way down (from 3 full steps or more, else the one learned before is kept). A sweep stops when under 30 % of the picture changes, unless the picture shift matches the sweep's earlier steps (a plain view changes little of the picture, #192, #205). Find corner raises the view to the same tilt. A swipe in the vendor app is about 155 x by 45 y |
| Night vision (auto, off, on), brightness, contrast, color, sharpness | `ccm_img_get`, `ccm_img_set` | Hardware panel | in use |
| Flip, power-line frequency | `ccm_misc_get`, `ccm_misc_set` | Hardware panel | in use |
| Microphone level and mute | `ccm_mic_get`, `ccm_mic_set` | Hardware panel | in use |
| Speaker level | `ccm_speaker_get`, `ccm_speaker_set` | Hardware panel | in use |
| SD card state, record on or off, format, repair, mount, unmount | `ccm_disk_get`, `ccm_disk_ctl`, `ccm_record_task_set` | Hardware panel | in use |
| Motion sensitivity (day and night), tracking, face marking | `ccm_alert_dev_get`, `ccm_alert_dev_set` | Hardware panel | in use |
| Alarm | `ccm_alert_action_get`, `ccm_alert_action_set` | Hardware panel | in use |
| Card record list | `ccm_box_get` | Footage | in use |
| Card playback | `ccm_replay` | Footage | in use: connects, sends no picture (#45) |
| Password | `ccm_pwd_set` | Change password | in use |
| Maker, model, firmware, chip, sensor, Wi-Fi chip | `ccm_dev_info_get` | Settings | not tried |
| Camera clock | `ccm_date_get`, `ccm_date_set` | Settings | not tried |
| Date, time, weekday and label on the picture | `ccm_osd_get`, `ccm_osd_set` | Settings | not tried |
| Camera name | `ccm_nick_set` | Settings | not tried |
| Restart | `ccm_reboot` | Settings | not tried |

The viewer also has controls that use no camera call. They work on this PC: Picture only, full screen, the zoom and the fit to the window, copy to this PC, the motion percent and box drawn from the decoded picture, the motion zones that leave parts of the picture out of them, the motion alert, and the browser page.

## Not in the viewer yet

Each row says what is missing before the part can be added. Save camera details, in Settings, saves the camera's answers to 14 read calls, without private fields. They include motion zones, the record task, the schedule, capabilities and the pan/tilt node (ranges, home, auxiliary commands). The list is `DETAIL_CALLS` in `src/mipc_local/device.py`.

| Part | Calls | What is missing |
|:--|:--|:--|
| Motion zones on the camera: parts of the picture that the camera's own motion detection ignores | `ccm_motion_mask_get`, `ccm_motion_mask_set` | The definition gives a grid width and height and one bitmap of up to 100 `int8` values per row. A read must show this camera's grid size and whether a bitmap holds one value per cell or 8 cells per byte. The viewer's own zones (Edit zones) work on this PC only. |
| Record schedule: days and hours instead of always | `ccm_record_task_get`, `ccm_record_task_set` (`sch.times`: weekday mask, start and end seconds) | The viewer sends only full-time recording, on or off. A read of the current task would show whether this firmware keeps time ranges. |
| Alarm and motion schedule | `ccm_schedule_get`, `ccm_schedule_set` | The schedule is a base64 string of 2-bit samples per hour. Its bit order is not known. |
| Event list: motion, face and alarm events | `ccm_msg_get` | The fields of one event item are not in the definition. |
| Capabilities: which parts this camera has | `ccm_cap_get` | The answer is one free-text string, and its format is not known. A read would let the viewer hide parts this camera lacks. |
| Privacy sleep: the camera stops the picture | `ccm_sleep_get`, `ccm_sleep_set` | The names appear in the app code, not in the definition, so the fields are not known. |
| Digital zoom | `ccm_crop_zoom_get`, `ccm_crop_zoom_set` | Same as privacy sleep: names only. |
| Talk: PC microphone to the camera speaker | `ccm_talk` | The camera returns a stream address for audio upload. The viewer would need an audio encoder and a sender. |
| Scenes: home and away event sets | `ccm_scene_get`, `ccm_scene_set` | The scenes cover external sensors. This camera has none known. |
| External sensors and the switch output | `ccm_exdev_*`, `ccm_exsw_get`, `ccm_exsw_set` | No external device is known on this camera. The Hardware panel already says there is no alarm jack. |
| Raw sensor tuning | `ccm_isp_ctl` | Named sensor commands with raw values. The command names and safe ranges are not in the definition. |

## Left out on purpose

| Part | Calls | Why |
|:--|:--|:--|
| Wi-Fi and network settings | `ccm_net_get`, `ccm_net_set` | One radio. A wrong write leaves the camera unreachable with no way back except a factory reset. See #59. |
| NTP servers and time zone | `ccm_ntp_get`, `ccm_ntp_set` | The camera has no internet route, so NTP cannot work. The time zone format is not known. Settings sets the clock from this PC instead. |
| Stream ports and protocol | `ccm_media_get`, `ccm_media_set` | A wrong port stops the live picture. The defaults work. |
| Firmware upgrade | `ccm_upgrade*` | The owner's rule: do not change the firmware. |
| Factory reset | `ccm_restore` | It wipes the camera, and the viewer cannot undo it. |
| Vendor cloud, servers, account, push messages | `ccm_server_*`, `ccm_proxy_*`, `ccm_notify`; `ccm_cloud_*` in the app code only | The viewer is local only. |
| Hardware self-test, debug, UART, iperf | `ccm_hardware_test*`, `ccm_debug`, `ccm_uart_set`; `ccm_iperf` in the app code only | Factory and service calls. |

## Resolution and frame rate

The definition has no encoder settings that a client can set. `ccm_media_set` holds only ports and the protocol. The main stream is 1280x720 at about 15 frames per second, and the second stream is smaller. The viewer offers both.
