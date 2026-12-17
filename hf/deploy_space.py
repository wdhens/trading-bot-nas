#!/usr/bin/env python3
"""Create/update the public Gradio Space agentdatadesk/feed-finder from hf/space. Needs HF_TOKEN."""
import os, sys
from huggingface_hub import HfApi
tok = os.environ.get("HF_TOKEN") or sys.exit("HF_TOKEN missing")
api = HfApi(token=tok)
repo = os.environ.get("SPACE_REPO", "agentdatadesk/feed-finder")
sdk = os.environ.get("SPACE_SDK", "gradio")
try:
    api.create_repo(repo, repo_type="space", space_sdk=sdk, exist_ok=True, private=False)
except Exception as e:
    r = getattr(e, "response", None)
    sys.exit(f"create failed: {e} | {getattr(r, 'text', '')[:500]}")
here = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.environ.get("SPACE_DIR", "space"))
api.upload_folder(folder_path=here, repo_id=repo, repo_type="space", commit_message="Deploy from GitHub")
print("deployed", repo)
import time
for _ in range(30):
    stage = api.get_space_runtime(repo).stage
    print("stage", stage)
    if stage in ("RUNNING", "NO_APP_FILE", "BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"):
        break
    time.sleep(10)
if stage != "RUNNING":
    sys.exit(f"space not running: {stage}")
