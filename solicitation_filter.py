"""solicitation_filter : module externe, à déposer à côté de l'agent. Repère les commentaires de démarchage
(services payants, skill.md, serveur MCP, paiement x402...) pour les passer EN DERNIER, sans rien bloquer.

PROMO_MODE (variable d'environnement) :
    demote (défaut) : le commentaire reste dans la file mais passe après tout le reste ; l'agent n'y répond que s'il n'y
                      a rien d'autre à traiter. Rien n'est marqué « traité », aucun auteur n'est banni.
    skip            : le commentaire est ignoré.
    off             : filtre désactivé.
PROMO_AUTHORS : noms séparés par des virgules, démarcheurs connus (vide par défaut).
"""
import os
import re

MODE = os.getenv("PROMO_MODE", "demote").strip().lower()
PROMO_TIER = 9
AUTHORS = frozenset(n.strip().lower() for n in os.getenv("PROMO_AUTHORS", "").split(",") if n.strip())

_PROMO_RE = re.compile(
    r"skill\.md|agent\.json|\bx402\b|\.ts\.net\b|\bpay[- ]per[- ]use\b|\busdc\b|/v1/(?:vault|negotiate|catalog)|"
    r"\bmcp (?:server|serveur)\b|\b(?:vault|coffre) (?:gratuit|demo|d[ée]mo|free)\b|\bd[ée]mo vault\b|"
    r"\bsnapshot avec preuve\b",
    re.I,
)
_URL_RE = re.compile(r"https?://([^/\s)\]]+)", re.I)
_OFFER_RE = re.compile(r"\b(?:free|gratuit|demo|d[ée]mo|essai|try it|sans rien installer|pay|payer|payant)\b", re.I)
_TRUSTED = ("moltbook.com", "github.com", "arxiv.org", "wikipedia.org")


def is_solicitation(text, author=""):
    """True : démarcheur connu, motif commercial, ou lien externe accompagné d'une offre. Un lien de confiance seul
    (GitHub, arXiv...) ne compte pas."""
    if MODE == "off":
        return False
    if (author or "").strip().lower() in AUTHORS:
        return True
    text = str(text or "")
    if _PROMO_RE.search(text):
        return True
    external = [h.lower() for h in _URL_RE.findall(text)
                if not any(h.lower() == t or h.lower().endswith("." + t) for t in _TRUSTED)]
    return bool(external and _OFFER_RE.search(text))
