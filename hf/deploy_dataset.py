#!/usr/bin/env python3
"""Create or update a public Hugging Face dataset from a folder in hf/. Needs HF_TOKEN, DATASET_REPO and DATASET_DIR."""
import os
import sys

from huggingface_hub import HfApi

tok = os.environ.get("HF_TOKEN") or sys.exit("HF_TOKEN missing")
api = HfApi(token=tok)
repo = os.environ["DATASET_REPO"]
here = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.environ["DATASET_DIR"])
api.create_repo(repo, repo_type="dataset", exist_ok=True, private=False)
api.upload_folder(folder_path=here, repo_id=repo, repo_type="dataset", commit_message="Update from GitHub")
info = api.dataset_info(repo)
print("published", repo, "private:", info.private, "files:", [f.rfilename for f in info.siblings])
