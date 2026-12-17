# Hugging Face refresh

`refresh.py` updates the public datasets `agentdatadesk/x402-feed-catalog` (full feed catalog, CC0) and
`agentdatadesk/agent-data-samples` (dated sample answers, last 30 days kept) once a day via
`.github/workflows/hf-refresh.yml`. Secret: repository secret `HF_TOKEN` (HF write token of the agentdatadesk account).

Only add a feed to `SAMPLE_FEEDS` if its source licence allows commercial reuse with attribution, and update the
table in the dataset card. DefiLlama-based feeds and feeds with "see source terms" are excluded until cleared.
