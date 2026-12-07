# Scan and review services

The review API owns the database connection. The model worker accepts an image and returns outlines in pixel coordinates. Only the worker loads PyTorch and the pretrained weights. Start both through the [root setup](../README.md) once the [model environment](model_service/README.md) is ready.

## Follow one scan

1. [city_geometry.py](pipeline/city_geometry.py) projects the boundary into UTM zone 17N and builds a grid of cells that intersect Ann Arbor.
2. [city_scan.py](pipeline/city_scan.py) claims one cell, adds context around its edges and requests a crop through [imagery.py](pipeline/imagery.py).
3. The [model adapter](pipeline/models/cvscan_remote.py) sends the crop to the worker. The [shared model interface](pipeline/models/base.py) converts the returned pixel coordinates to map coordinates.
4. The scanner assigns each outline to its owning cell and clips it at the city boundary. [scan_store.py](pipeline/scan_store.py) checks geometry and overlap, stores detections, and records insertions and later edits.
5. [review_api.py](pipeline/review_api.py) serves the map layers, review actions and downloads. The default API address is [localhost on port 8011](http://127.0.0.1:8011/docs).

PostGIS stores the shapes in WGS 84. The pipeline measures footprints in meters after projecting them to EPSG:32617. The batch scanner grants export status when it saves a retained polygon. Use the detection event history to find later confirmation, rejection and editing actions.
