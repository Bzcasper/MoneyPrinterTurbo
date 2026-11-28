# %%
"""Deterministic Money Printer Turbo storyboard benchmark, no provider secrets."""
import json
import kaggle_benchmarks as kbench

PROMPT = """
Generate a production-ready 30-second vertical (9:16) educational short
explaining why smartphones get warm while charging and how to reduce avoidable
heat. Audience: everyday smartphone owners. Use safe, factual general advice.
Return exactly one JSON object, with no Markdown or commentary:
{
  "title": "short useful title",
  "aspect_ratio": "9:16",
  "hook": "a curiosity-led first line",
  "scenes": [
    {
      "duration_seconds": 7,
      "visual_prompt": "specific filmable scene with subject, location, lighting and visual action",
      "voiceover": "original conversational spoken line",
      "onscreen_text": "short caption, at most 12 words",
      "camera_direction": "specific framing or camera motion",
      "transition": "specific transition to the next scene"
    }
  ],
  "call_to_action": "practical takeaway"
}
Constraints: exactly four scenes, with integer durations totaling exactly
30 seconds. First scene hooks viewers, middle scenes explain charging,
warmth and ventilation, final scene ends with a useful takeaway.
No trademarks, copyrighted characters or guaranteed product claims.
"""

def _nonempty(value, n=1):
    return isinstance(value, str) and len(value.split()) >= n

def score_storyboard(raw) -> float:
    if not isinstance(raw, str):
        return 0.0
    text = raw.strip()
    fence = chr(96) * 3
    if text.startswith(fence):
        lines = text.splitlines()
        text = chr(10).join(lines[1:-1]).strip() if len(lines) > 2 else ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return 0.0
    if not isinstance(data, dict):
        return 0.0
    score = 10
    if data.get("aspect_ratio") == "9:16":
        score += 8
    if _nonempty(data.get("title"), 2):
        score += 4
    if _nonempty(data.get("hook"), 5):
        score += 8
    scenes = data.get("scenes")
    if not isinstance(scenes, list):
        return float(score)
    if len(scenes) == 4:
        score += 12
    durations = [s.get("duration_seconds") if isinstance(s, dict) else None for s in scenes]
    if all(type(d) is int for d in durations) and sum(durations) == 30:
        score += 10
    if len(scenes) == 4 and all(type(d) is int and 4 <= d <= 10 for d in durations):
        score += 6
    if len(scenes) == 4 and all(isinstance(s, dict) and _nonempty(s.get("visual_prompt"), 9) for s in scenes):
        score += 10
    if len(scenes) == 4 and all(isinstance(s, dict) and _nonempty(s.get("voiceover"), 5) for s in scenes):
        score += 10
    if len(scenes) == 4 and all(isinstance(s, dict) and _nonempty(s.get("onscreen_text")) and len(s["onscreen_text"].split()) <= 12 for s in scenes):
        score += 8
    if len(scenes) == 4 and all(isinstance(s, dict) and _nonempty(s.get("camera_direction"), 2) for s in scenes):
        score += 4
    if len(scenes) == 4 and all(isinstance(s, dict) and _nonempty(s.get("transition")) for s in scenes):
        score += 4
    if _nonempty(data.get("call_to_action"), 3):
        score += 3
    spoken = " ".join([str(data.get("hook", ""))] +
                      [str(s.get("voiceover", "")) for s in scenes if isinstance(s, dict)]).lower()
    if "warm" in spoken or "heat" in spoken:
        score += 1
    if "charg" in spoken:
        score += 1
    if "air" in spoken or "ventilat" in spoken or "breath" in spoken:
        score += 1
    return float(min(score, 100))

# %%
@kbench.task(
    name="mpt-storyboard-readiness-v1",
    description="Single-call 30-second vertical video storyboard structure and script readiness."
)
def mpt_storyboard_readiness(llm) -> float:
    return score_storyboard(llm.prompt(PROMPT))

# %%
mpt_storyboard_readiness.run(kbench.llm)
