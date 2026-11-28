# Kaggle Community Benchmarks for Money Printer Turbo

A one-call 30-second vertical video script and storyboard task. The deterministic 0-100 score checks valid JSON, vertical aspect ratio, four scenes, total duration, filmable prompts, voiceover, captions, framing, transitions, and topical relevance.

This is a structural readiness test, not proof of creativity, factual accuracy, cinematic quality, or video-rendering ability. Human review is required. No credentials, external API calls outside the Kaggle model proxy, or media assets are included.

Commands from the ROG repo:
1. kaggle benchmarks quota
2. kaggle benchmarks tasks push mpt-storyboard-readiness-v1 -f deploy/kaggle/benchmarks/mpt_storyboard_readiness.py --wait 100
3. kaggle benchmarks tasks status mpt-storyboard-readiness-v1
4. kaggle benchmarks tasks run mpt-storyboard-readiness-v1 -m gemini-3.8-flash -m gpt-5.4-mini-2026-03-17 --wait 100
5. kaggle benchmarks tasks download mpt-storyboard-readiness-v1

Never use ALL model runs without an explicit budget. Kaggle benchmark credentials are stored privately outside the repo, in ~/.local/share/mpt-kaggle-benchmarks/.env, mode 0600. Do not publish the task publicly without reviewing its source and model outputs.

Kaggle benchmark dashboard: https://www.kaggle.com/benchmarks/tasks
