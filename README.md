# Darshan feed

Daily temple darshan for the Sanatan Panchang app, from each temple's own YouTube channel.

- `data/temples.json`: the temples, their categories (Jyotirlinga, Shakti Peeth, Char Dham, ...) and regions. Edit this to add a temple.
- `scripts/collect.py`: reads each channel's public feed (no API key) and writes `data/darshan.json`.
- `.github/workflows/darshan.yml`: runs three times a day and publishes `darshan.json` on the `feed` branch.

The app reads `https://raw.githubusercontent.com/<owner>/darshan-feed/feed/darshan.json`.

## Rules

- Only links and video IDs are stored. No images or videos are copied. The app shows YouTube's thumbnail and opens the video on YouTube.
- This repo is public. Never commit keys, tokens or keystores. The workflow needs none.
- `needs_check: true` means we have not confirmed the temple trust runs that channel. Confirm, or remove the temple, before a release.

## Run locally

```
python -I scripts/collect.py --check
python -I scripts/collect.py
```

## Adding a temple

Add a line to `temples` in `data/temples.json` with its YouTube `channel_id` (starts with `UC`) and its `categories`. If the channel titles its darshan with only the date, add `"match": "any"`.
