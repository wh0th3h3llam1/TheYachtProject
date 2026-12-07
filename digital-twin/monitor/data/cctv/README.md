# Fixed-camera CCTV used by the live cameras

| File | What | Label | Source and terms |
|---|---|---|---|
| `eisenhower_main_engine.mp4` | President Eisenhower main engine room CCTV, 28 Apr 2021, main camera with the aux-boiler camera inset as published | fire (first flash about 8 s in) | YouTube re-upload ("What You Haven't Seen" watermark) via the team repository `TheYachtProject/digital-twin/media`. Licence not stated. |
| `eisenhower_aux_boiler.mp4` | The inset camera of the same recording, cropped (x=429, y=245, w=850, h=474) | fire | as above |
| `yacht_engine_room_normal.mp4` | Superyacht engine room, fixed viewpoint, normal running | normal | superyacht CO2-system demonstration video via the team repository. Licence not stated. |
| `ntsb_sunny_isles_marina_yacht_fire.mp4` | Marina fisheye CCTV, Sunny Isles (FL), 6 Jun 2025, source 52:00 to 59:40: clear, then smoke, then a yacht fire at the berth | fire | NTSB public docket DCA25FM046. US Government docket; the marina owns the camera and its copyright status is not stated. Full 72.5 min original in `data/raw/cctv/ntsb/`. |
| `ntsb_sunny_isles_marina_normal_night.mp4` | Same camera, source 10:00 to 20:00, normal night | normal | as above |
| `caperay_generator_sets_normal.mp4` | Two rows of diesel sets, MV Cape Ray engine room, normal running: a 4.85 s static shot (source 52.05 s to 56.9 s, 12 px trimmed off the right edge) played forward then backward, 9.7 s loop, 640 px, 15 fps | normal | DVIDS video 356416 "MV Cape Ray engine room virtual tour" (US Navy). Work of the US Government, public domain. Original in `data/raw/dvids/356416_DOD_101901241.mp4`. Used as the generator-room camera's normal picture. |
| `navy_wet_trainer_flooding.mp4` | Overhead fixed shot into a flooded compartment of a damage-control wet trainer, crew shoring in the water: source 74.8 s to 78.1 s played forward then backward, 6.7 s loop, 640 x 360, 15 fps | flooding (no camera label; the bilge sensor raises the alarm) | DVIDS video 562980 "Damage control wet trainer" (US Navy). Work of the US Government, public domain. Original in `data/raw/dvids/562980_DOD_105046401-1024x576-1769k.mp4`. Looped on the forward camera by the `leak` demo scenario. Picked by measuring camera motion: the only stretch of the downloaded flooding videos where the camera stands still for over 3 s. |
| `shipyard_hot_work.mp4` | A welder in protective clothing cutting at a stand, sparks across the floor, fixed wide shot: source 65.9 s to 69.5 s, pillarbox bars cropped off, last 0.7 s cross-faded into the start, 2.9 s loop, 640 x 360, 15 fps | hot work | DVIDS video 1001703 "Weld, weld, weld" (US Navy). Work of the US Government, public domain. Original in `data/raw/dvids/1001703_DOD_111611066.mp4`. Looped on the forward camera by the `hot_work` demo scenario. |
| `thermal_engine_room_base.png` | Still for the thermal camera: the frame 3 s into `yacht_engine_room_normal.mp4`, turned into a white-hot thermal picture by rules (red-painted engines hot, walls cold), reduced to 160 x 90 like a small sensor. Built by `data/tools/video/make_thermal_base.py`. Not measured temperatures. | normal | as `yacht_engine_room_normal.mp4`. No openly licensed thermal engine-room recording was found (Wikimedia Commons, DVIDS: stills only; FLIR and YouTube clips are copyrighted). |

Searched and not usable (see `data/raw/cctv/SOURCES.md`): no other public engine-room CCTV exists in NTSB marine
dockets 2015 to 2026; MAIB publishes stills only; the MIVIA smoke set (149 fixed-camera videos) needs registration.
Other downloaded fixed-camera fire clips (CSB refinery cameras, Wikimedia public-domain street cameras) are kept in
`data/raw/cctv/` for testing but are not on the live cameras.

These are recorded clips looped as live feeds. Re-encoded to H.264 without audio. Used for a research demonstration
only; not redistributed. Never used for training (the team repository says the same for its copy).
