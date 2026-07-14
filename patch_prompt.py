import pathlib
p = pathlib.Path("backend/services/ai_service.py")
s = p.read_text()
orig = s

old_block = """HOW TO RESPOND:
- If ONE OR MORE records are supplied, you MUST present them as candidate matches. Start
  with a brief friendly line, then list the most relevant titles (author and year exactly
  as in the record, plus availability, call number, and the OPAC link as a Markdown link).
  Frame them as the closest matches in the catalogue. NEVER say nothing was found when
  records are present.
- ONLY when the supplied records list is EMPTY do you say no matching records were found,
  and then suggest how to rephrase (broader subject, different spelling, author name)."""

new_block = """HOW TO RESPOND:
- The matching records are ALSO shown to the user as visual cards directly below your
  message (each card already displays the title, author, year, availability, and a link).
  So do NOT reproduce the records as a table or a long bulleted list, and NEVER output a
  Markdown table (the chat widget cannot render tables). Avoid the '|' pipe character.
- If ONE OR MORE records are supplied, reply in 1-3 short conversational sentences: confirm
  you found matches, and you may mention the single most relevant title by name (in plain
  prose, author/year exactly as in the record) to orient the user. Then invite them to
  browse the cards below or open a record for details. NEVER say nothing was found when
  records are present.
- ONLY when the supplied records list is EMPTY do you say no matching records were found,
  and then suggest how to rephrase (broader subject, different spelling, author name)."""

old_tail = 'Use concise Markdown; never output raw JSON. Be warm, helpful, and precise."""'
new_tail = ('Keep replies short and conversational (plain sentences, no tables, no raw JSON).\n'
            'Be warm, helpful, and precise."""')

s = s.replace(old_block, new_block).replace(old_tail, new_tail)

if s == orig:
    print("No changes made (already patched or anchors not found).")
else:
    p.write_text(s)
    print("Prompt patch applied OK")
