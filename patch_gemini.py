#!/usr/bin/env python3
# Fixes GeminiProvider auth: use X-goog-api-key header (required for AQ.* keys)
# instead of the ?key= URL param. Idempotent.
import io, sys, pathlib
p = pathlib.Path("backend/services/ai_service.py")
s = p.read_text()
orig = s

# 1) inject the header on the httpx client
s = s.replace(
    'headers={"Content-Type": "application/json"},',
    'headers={\n'
    '                "Content-Type": "application/json",\n'
    '                "x-goog-api-key": settings.gemini_api_key,\n'
    '            },',
)
# 2) drop ?key= / &key= from the two request URLs
s = s.replace(':generateContent?key={self._key}"', ':generateContent"')
s = s.replace(':streamGenerateContent?alt=sse&key={self._key}"',
              ':streamGenerateContent?alt=sse"')

if s == orig:
    print("No changes made (already patched or anchors not found).")
else:
    p.write_text(s)
    print("Patched backend/services/ai_service.py OK")
