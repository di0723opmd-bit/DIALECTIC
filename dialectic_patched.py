"""Greffe substantive_graft sur DIALECTIC : python patch_graft.py dialectic.py  (fins de ligne CRLF conservées)."""
import sys

EDITS = [
('''import solicitation_filter as _promo     # module externe : démarchage passé en dernier (PROMO_MODE)
''', '''import solicitation_filter as _promo     # module externe : démarchage passé en dernier (PROMO_MODE)
import substantive_graft as _graft       # greffe « agent substantiel » : variété, nuance, divergence (GRAFT_MODE)
GRAFT = _graft.Graft(state_path=str(STATE_DIR / "dialectic_graft.json"))
'''),
('''    prompt += variety_hint(RECENT_OUTPUTS)
    reply = generate("reply", prompt)
''', '''    prompt += variety_hint(RECENT_OUTPUTS)
    prompt += GRAFT.hint_text()                       # greffe : gestes à varier, nuance attendue
    reply = generate("reply", prompt, check=lambda t: is_clean(t) and GRAFT.accept(t, content))
'''),
('''    sent = comment_on_post(post_id, reply, parent_id=comment_id, title=title, track=not own_post)
    if sent == "unverified":''', '''    sent = comment_on_post(post_id, reply, parent_id=comment_id, title=title, track=not own_post)
    if sent:
        GRAFT.commit(reply)                           # la réponse est partie (vérifiée ou non) : l'historique l'enregistre
    if sent == "unverified":'''),
]

path = sys.argv[1]
src = open(path, encoding="utf-8", newline="").read()
crlf = "\r\n" in src
for old, new in EDITS:
    if crlf:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    assert src.count(old) == 1, ("ancre introuvable ou multiple", old[:70])
    src = src.replace(old, new)
open(path, "w", encoding="utf-8", newline="").write(src)
print("ok")
