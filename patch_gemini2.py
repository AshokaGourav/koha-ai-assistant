#!/usr/bin/env python3
# Patch 2: disable Gemini "thinking" (empty-reply fix) + robust multi-part parse.
# Idempotent.
import pathlib
p = pathlib.Path("backend/services/ai_service.py")
s = p.read_text()
orig = s

# 1) complete_json: add thinkingConfig to generationConfig
s = s.replace(
    '                "responseMimeType": "application/json",\n'
    '            },',
    '                "responseMimeType": "application/json",\n'
    '                "thinkingConfig": {"thinkingBudget": 0},\n'
    '            },',
)

# 2) complete_json: join all text parts + guard empty
s = s.replace(
    '            return data["candidates"][0]["content"]["parts"][0]["text"]\n',
    '            parts = data["candidates"][0]["content"]["parts"]\n'
    '            text = "".join(pp.get("text", "") for pp in parts)\n'
    '            if not text.strip():\n'
    '                raise AIProviderError("Gemini returned an empty response")\n'
    '            return text\n',
)

# 3) stream: add thinkingConfig to generationConfig
s = s.replace(
    '                "maxOutputTokens": self.settings.ai_max_tokens,\n'
    '            },\n'
    '        }\n'
    '        url = f"/models/{self.settings.ai_model}:streamGenerateContent?alt=sse"',
    '                "maxOutputTokens": self.settings.ai_max_tokens,\n'
    '                "thinkingConfig": {"thinkingBudget": 0},\n'
    '            },\n'
    '        }\n'
    '        url = f"/models/{self.settings.ai_model}:streamGenerateContent?alt=sse"',
)

if s == orig:
    print("No changes made (already patched or anchors not found).")
else:
    p.write_text(s)
    print("Patch 2 applied to backend/services/ai_service.py OK")
