# Run the SAM 3 worker

The worker turns an aerial image into scored building outlines. It uses the Hugging Face Transformers implementation of SAM 3 and loads its checkpoint from local disk. A separate Python environment keeps PyTorch out of the review API.

From the repository root, create the worker environment and install its dependencies.

```sh
python3.11 -m venv .venv-model
.venv-model/bin/python -m pip install -r backend/model_service/requirements.txt
```

Request access on the [SAM 3 model card](https://huggingface.co/facebook/sam3). Once your account has access, sign in and download the revision recorded in the project database.

```sh
.venv-model/bin/hf auth login
.venv-model/bin/hf download facebook/sam3 --revision 3c879f39826c281e95690f02c7821c4de09afae7
```

Set `SAM3_MODEL_DIR` in the root `.env` to the absolute snapshot directory printed by the download command. Set `SAM3_MODEL_VERSION=facebook/sam3@3c879f39826c281e95690f02c7821c4de09afae7` so scans record their source. The example sets `SAM3_DEVICE=auto` to select an available accelerator or CPU.

`npm run dev` starts the worker when the local environment is present. To run just the worker, use `npm run dev:model`. Check [the health endpoint](http://127.0.0.1:8012/health) for checkpoint configuration, device and load status. Weights load on the first detection request. [app.py](app.py) handles requests, and [sam3_service.py](sam3_service.py) runs the prompts and traces the mask boundaries.
