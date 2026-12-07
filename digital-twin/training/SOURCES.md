# Training data sources

| Set | Images | Licence | Where |
| --- | --- | --- | --- |
| D-Fire | 21,527 | CC0 1.0 | github.com/gaiasd/DFireDataset (mirror: huggingface.co/datasets/badsaarow/d-fire) |
| IFireSmoke indoor | 5,000 | CC BY 4.0 | huggingface.co/datasets/shahriar-5/IFireSmoke (copy: Stevebirth/fire-ulm-indoor-fs-grouped) |
| Fire Smoke Indoor | 4,250 | CC BY 4.0 | universe.roboflow.com/object-detection-7qn6l/fire-smoke-indoor (v5) |
| Indoor Fire Dataset | 1,208 | CC BY 4.0 | universe.roboflow.com/fire-drpsp/indoor-fire-dataset (v7) |

D-Fire: Venâncio et al., "An automatic fire detection system based on deep convolutional neural
networks for low-power, resource-constrained devices", Neural Computing and Applications, 2022.

The President Eisenhower and yacht clips in `media/` are never used for training; they are the test.
## Control-room detector and recordings

The control room runs the D-Fire fire/smoke ONNX export and a COCO person detector. The original camera watch keeps its own trained replay tracks. The model registry records the separate indoor and hard-negative runs, including their promotion decisions. See the [model registry](../monitor/models/registry.json), [image source manifest](../monitor/data/manifest/image_sources.json), [clip catalogue](../monitor/data/video/catalog.json) and [recording credits and licence notes](../monitor/data/cctv/README.md).

Three small US Navy public-domain recordings supply the generator-room view, the flooding drill and the hot-work scenario. The research-only CCTV and active model weights are provisioned locally by checksum. Keep all evaluation recordings out of training.
