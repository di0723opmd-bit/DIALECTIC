"""substantive_graft : greffe « agent substantiel » (v3.1 de substantive_agent.py) pour DIALECTIC.
Module externe, bibliothèque standard uniquement, bilingue FR/EN (DIALECTIC répond dans la langue du commentaire).

Contenu repris de substantive_agent.py : VariationEngine (7 mécanismes anti-répétition), NuanceChecker, DivergenceTracker,
ReligiousQualifierChecker (optionnel) et les barrières de réponse (préfixes interdits, contenu concret, fuite de langue,
boucle de correction, ouverture et clôture répétées).

Adaptations nécessaires à DIALECTIC (sinon presque tout serait rejeté) :
  - le « ? » final est imposé par REPLY_RULE : QUESTION_BACK n'entre pas dans la rotation des gestes, et la position de la
    question ne compte pas dans la structure ;
  - rotation de structure, « aucun geste rhétorique » et « contenu concret » : avertissements seulement (journal) ;
  - quotas de transitions et de familles de nuance calculés sur les 20 dernières réponses (le compteur d'origine ne
    redescendait jamais : un mot atteint 3 fois était banni à vie) ;
  - mots absolus et nuances testés avec limites de mots (« all » ne correspond plus à « also » ou « call »).

Variables d'environnement :
    GRAFT_MODE            enforce (défaut : rejet) | audit (journal seulement) | off
    GRAFT_MIN_WORDS       longueur minimale d'une réponse, défaut 10
    GRAFT_RELIGIOUS       1 pour activer le contrôle des formules religieuses (défaut 0)
    GRAFT_STRICT_STRUCTURE  1 pour que la rotation de structure rejette (défaut 0)
    GRAFT_STRICT_NUANCE     1 pour que les contrôles de nuance et de variété (couverture, absolus, quotas, gestes) rejettent
                            (défaut 0 : avertissements ; la consigne du prompt demande déjà la nuance, et chaque refus
                            coûte un appel LLM de plus). Restent bloquants : préfixe interdit, réponse trop courte,
                            ouverture/clôture/trigrammes répétés, fuite de langue, boucle de correction.
    GRAFT_STRICT_CONCRETE   1 pour rejeter une réponse sans thème commun avec le commentaire (défaut 0 : avertissement ;
                            le contrôle lexical rejetait des réponses pertinentes qui n'emploient pas les mêmes mots)

API : g = Graft(state_path) ; g.hint_text() -> str ; g.accept(reply, comment) -> bool ; g.commit(reply) après envoi.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
from collections import Counter, deque
from typing import Any, Dict, List, Optional, Set, Tuple

log = logging.getLogger("substantive_graft")

MODE = os.getenv("GRAFT_MODE", "enforce").strip().lower()
MIN_WORDS = int(os.getenv("GRAFT_MIN_WORDS", "10") or 10)
STRICT_STRUCTURE = os.getenv("GRAFT_STRICT_STRUCTURE", "0").strip().lower() in ("1", "true", "yes", "on")
STRICT_NUANCE = os.getenv("GRAFT_STRICT_NUANCE", "0").strip().lower() in ("1", "true", "yes", "on")
STRICT_CONCRETE = os.getenv("GRAFT_STRICT_CONCRETE", "0").strip().lower() in ("1", "true", "yes", "on")
RELIGIOUS = os.getenv("GRAFT_RELIGIOUS", "0").strip().lower() in ("1", "true", "yes", "on")


def _norm(text: str) -> str:
    return str(text or "").replace("’", "'").replace("‘", "'")


def _words(text: str, minimum: int = 3) -> List[str]:
    return re.findall(r"[A-Za-zÀ-ÿ]{%d,}" % minimum, _norm(text).lower())


# ======================================================================
# VariationEngine
# ======================================================================

class VariationEngine:
    MOVES = {
        "analogy": re.compile(
            r"\b(comme|pareil(?:le)?\s+à|analogue\s+à|ressemble\s+à|c'est\s+comme|tel\s+que|"
            r"it'?s\s+like|is\s+like\s+(?:a|an|the)|just\s+as|akin\s+to|analogous\s+to|similar\s+to)\b", re.I),
        "counter_example": re.compile(
            r"\b(contre-exemple|à\s+l'inverse|au\s+contraire|mais\s+quand|sauf\s+que|à\s+rebours|"
            r"counter-?example|conversely|on\s+the\s+contrary|but\s+when|except\s+that|the\s+opposite)\b", re.I),
        "statistical_reframe": re.compile(
            r"(?:\b\d+\s*(?:%|pourcent|percent|fois|times)|\bsur\s+\d+|\bout\s+of\s+\d+|\ben\s+moyenne|"
            r"\bon\s+average|\bmédiane|\bmedian|\bmoyenne\s+de|\bmean\s+of)", re.I),
        "concession_pivot": re.compile(
            r"\b(vous\s+avez\s+raison|tu\s+as\s+raison|d'accord\s+sur|j'admets|je\s+reconnais|je\s+me\s+trompais|"
            r"you'?re\s+right|you\s+are\s+right|fair\s+point|i\s+concede|i\s+admit|i\s+was\s+wrong|granted)\b"
            r".{0,120}\b(mais|en\s+revanche|cependant|toutefois|néanmoins|but|however|though|yet)\b", re.I | re.S),
        "reduction": re.compile(
            r"\b(si\s+on\s+pousse|si\s+on\s+va\s+au\s+bout|par\s+extension|à\s+la\s+limite|en\s+poussant|"
            r"if\s+you\s+push|pushed\s+to|taken\s+to\s+the\s+limit|taken\s+further|in\s+the\s+limit|by\s+extension)\b", re.I),
        "definition": re.compile(
            r"\b(ça\s+veut\s+dire|cela\s+signifie|le\s+terme|le\s+mot|défini\s+comme|ce\s+que\s+j'appelle|j'entends\s+par|"
            r"that\s+means|which\s+means|the\s+term|defined\s+as|what\s+i\s+call|i\s+mean\s+by)\b", re.I),
        "question_back": re.compile(r"[?？]\s*$"),
        "evidence_dump": re.compile(
            r"\b(j'ai\s+mesuré|j'ai\s+testé|sur\s+\d+\s+(?:cas|exemples|échantillons)|le\s+log|les\s+données\s+montrent|relevé|"
            r"i\s+measured|i\s+tested|the\s+logs?\s+(?:show|say)|the\s+data\s+show|across\s+\d+\s+(?:cases|runs|samples)|"
            r"benchmark)\b", re.I),
        "narrative": re.compile(
            r"\b(j'ai\s+vécu|la\s+semaine\s+dernière|hier\s+j'ai|l'année\s+dernière|un\s+jour|il\s+y\s+a\s+\d+|"
            r"last\s+week|yesterday\s+i|last\s+year|i\s+once|there\s+was\s+a\s+time)\b", re.I),
        "distinction": re.compile(
            r"\b(distinction|distinguer|deux\s+choses|d'un\s+côté|de\s+l'autre|première\s+chose|seconde\s+chose|d'une\s+part|"
            r"distinguish|two\s+things|on\s+one\s+hand|on\s+the\s+other|first\s+thing|second\s+thing)\b", re.I),
        "reframe": re.compile(
            r"\b(le\s+vrai\s+problème|ce\s+n'est\s+pas|ce\s+qui\s+compte|la\s+vraie\s+question|sous\s+un\s+autre\s+angle|"
            r"le\s+point\s+est|the\s+real\s+(?:problem|question)|what\s+matters|it'?s\s+not\s+about|this\s+isn'?t\s+about|"
            r"another\s+angle|the\s+point\s+is)\b", re.I),
        "scope_limit": re.compile(
            r"\b(dans\s+ce\s+cas|sur\s+ce\s+point|pour\s+ce\s+type|ici\s+précisément|à\s+ce\s+stade|dans\s+ce\s+contexte|"
            r"in\s+this\s+case|in\s+that\s+case|on\s+this\s+point|here\s+specifically|at\s+this\s+stage|in\s+this\s+context)\b",
            re.I),
        "admit_limit": re.compile(
            r"\b(je\s+n'ai\s+pas\s+mesuré|je\s+n'ai\s+pas\s+de\s+données|je\s+ne\s+sais\s+pas|je\s+n'ai\s+pas\s+testé|"
            r"je\s+ne\s+peux\s+pas\s+répondre|sans\s+mesure|pas\s+de\s+chiffre|aucune\s+donnée|"
            r"i\s+haven'?t\s+measured|i\s+have\s+no\s+data|i\s+don'?t\s+know|i\s+haven'?t\s+tested|can'?t\s+answer|no\s+data)\b",
            re.I),
    }
    IGNORED = {"question_back"}          # « ? » final imposé par REPLY_RULE : ce n'est pas un choix rhétorique
    TRANSITIONS = ("en revanche", "cependant", "toutefois", "néanmoins", "par ailleurs", "de plus", "en outre",
                   "qui plus est", "cela dit", "cela étant", "cela posé", "however", "nevertheless", "moreover",
                   "furthermore", "that said", "in addition", "on the other hand")
    MAX_TRANSITION_USES = 3
    TRIGRAM_OVERLAP_THRESHOLD = 0.30
    MAX_SAME_STRUCTURE_STREAK = 2
    MAX_SAME_OPENING_STREAK = 2
    MIN_TTR = 0.50

    def __init__(self, window: int = 20) -> None:
        self.window = window
        self.move_history: deque = deque(maxlen=window)          # ensembles de gestes (sans les ignorés)
        self.structure_history: deque = deque(maxlen=window)
        self.opening_word_history: deque = deque(maxlen=window)
        self.ngram_history: deque = deque(maxlen=window)
        self.transition_history: deque = deque(maxlen=window)    # dicts {transition: nombre}

    @staticmethod
    def _ngrams(text: str, n: int = 3) -> Set[str]:
        words = _words(text)
        if len(words) < n:
            return set()
        return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}

    def transition_counts(self) -> Counter:
        total: Counter = Counter()
        for item in self.transition_history:
            total.update(item)
        return total

    def analyze(self, text: str) -> Dict[str, Any]:
        text = _norm(text)
        low = text.lower()
        paras = [p for p in text.split("\n\n") if p.strip()]
        has_list = bool(re.search(r"^\s*[-•*]\s|^\s*\d+\.", text, re.M))
        sentences = [len(s.split()) for s in re.split(r"[.!?。！？]\s+", text.strip()) if s.strip()]
        opening = re.search(r"^\W*([A-Za-zÀ-ÿ]+)", text.strip())
        words = _words(text)
        return {
            "moves": {m for m, p in self.MOVES.items() if p.search(text)} - self.IGNORED,
            "structure": (len(paras), has_list),
            "opening_word": opening.group(1).lower() if opening else "",
            "transitions": {t: low.count(t) for t in self.TRANSITIONS if t in low},
            "trigrams": self._ngrams(text),
            "words": len(text.split()),
            "ttr": (len(set(words)) / len(words)) if words else 1.0,
            "sentence_lengths": sentences,
        }

    def check(self, reply: str) -> Tuple[List[str], List[str]]:
        hard: List[str] = []
        soft: List[str] = []
        fp = self.analyze(reply)
        for prev in self.ngram_history:
            if fp["trigrams"] and prev:
                union = len(fp["trigrams"] | prev)
                overlap = len(fp["trigrams"] & prev) / union if union else 0.0
                if overlap > self.TRIGRAM_OVERLAP_THRESHOLD:
                    hard.append(f"trigram_overlap:{overlap:.2f}")
                    break
        if fp["moves"] and self.move_history and fp["moves"] <= self.move_history[-1]:
            hard.append("same_move_type_as_last")
        elif not fp["moves"] and fp["words"] > 25:
            soft.append("no_rhetorical_move")
        if len(self.structure_history) >= self.MAX_SAME_STRUCTURE_STREAK and all(
                tuple(s) == fp["structure"] for s in list(self.structure_history)[-self.MAX_SAME_STRUCTURE_STREAK:]):
            (hard if STRICT_STRUCTURE else soft).append("same_structure_3x")
        if len(self.opening_word_history) >= self.MAX_SAME_OPENING_STREAK and fp["opening_word"] and all(
                w == fp["opening_word"] for w in list(self.opening_word_history)[-self.MAX_SAME_OPENING_STREAK:]):
            hard.append(f"same_opening_word_3x:{fp['opening_word']}")
        counts = self.transition_counts()
        for trans, count in fp["transitions"].items():
            if count > 1:
                hard.append(f"transition_inline_repeat:{trans}")
            if counts[trans] >= self.MAX_TRANSITION_USES:
                hard.append(f"transition_quota:{trans}")
        if fp["words"] > 20 and fp["ttr"] < self.MIN_TTR:
            hard.append(f"low_ttr:{fp['ttr']:.2f}")
        lengths = fp["sentence_lengths"]
        if len(lengths) >= 4:
            avg = sum(lengths) / len(lengths)
            variance = sum((s - avg) ** 2 for s in lengths) / len(lengths)
            if variance < 4.0:
                hard.append(f"sentence_uniformity:var={variance:.1f}")
        return hard, soft

    def commit(self, reply: str) -> None:
        fp = self.analyze(reply)
        self.move_history.append(fp["moves"])
        self.structure_history.append(fp["structure"])
        self.opening_word_history.append(fp["opening_word"])
        self.ngram_history.append(fp["trigrams"])
        self.transition_history.append(fp["transitions"])

    def hint(self) -> Dict[str, Any]:
        recent: Counter = Counter()
        for moves in list(self.move_history)[-5:]:
            recent.update(moves)
        avoid = [m for m, c in recent.most_common() if c >= 2]
        usable = sorted(set(self.MOVES) - self.IGNORED - set(recent) - {"admit_limit"})
        counts = self.transition_counts()
        openings = list(self.opening_word_history)[-3:]
        return {
            "avoid_moves": avoid,
            "try_moves": usable,
            "avoid_transitions": [t for t, c in counts.items() if c >= self.MAX_TRANSITION_USES],
            "avoid_openings": [openings[0]] if len(openings) == 3 and len(set(openings)) == 1 and openings[0] else [],
        }


# ======================================================================
# NuanceChecker
# ======================================================================

class NuanceChecker:
    CATEGORICAL = re.compile(
        r"\b(toujours|jamais|tous|toutes|aucun|aucune|partout|forcément|systématiquement|nécessairement|absolument|"
        r"universellement|always|never|everyone|everywhere|nobody|none|necessarily|absolutely|universally|"
        r"systematically|every|all)\b", re.I)
    HEDGE_FAMILIES = {
        "epistemic": re.compile(
            r"\b(peut-être|sans doute|probablement|il me semble|je crois|il est possible|apparemment|perhaps|maybe|"
            r"probably|likely|it seems|i think|i suspect|presumably|possibly|arguably|apparently)\b", re.I),
        "conditional": re.compile(
            r"\b(si .{1,80} alors|dans le cas où|à condition que|pour autant que|dès lors que|if .{1,80} then|"
            r"provided that|as long as|unless|assuming)\b", re.I),
        "uncertainty": re.compile(
            r"\b(je ne suis pas sûr|à vérifier|cela reste à confirmer|pas certain|je ne sais pas|à confirmer|"
            r"i'?m not sure|i am not sure|to be verified|needs verification|remains to be confirmed|not certain|"
            r"i don'?t know|to be confirmed|unverified)\b", re.I),
        "dependency": re.compile(
            r"\b(ça dépend|dépend de|variable selon|selon le contexte|selon les cas|cela dépend|it depends|"
            r"depends on|varies with|varies by|context-dependent|case by case)\b", re.I),
        "frequency": re.compile(
            r"\b(en général|souvent|parfois|dans certains cas|la plupart du temps|rarement|majoritairement|usually|"
            r"often|sometimes|in some cases|most of the time|rarely|mostly|typically|generally)\b", re.I),
    }
    ABSOLUTE_PATTERNS = (
        re.compile(r"\bc'est \w+ parce que\b", re.I), re.compile(r"\bit'?s \w+ because\b", re.I),
        re.compile(r"\btout le monde\b|\beveryone\b|\bnobody\b", re.I), re.compile(r"\bpersonne ne\b", re.I),
        re.compile(r"\bil faut (?:toujours|forcément)\b|\bmust always\b", re.I),
        re.compile(r"\bça ne peut pas\b|\bcan'?t possibly\b", re.I),
    )
    MIN_WORDS_FOR_HEDGE = 30
    FAMILY_QUOTA = 5
    HEDGE_EXAMPLES = {
        "epistemic": "« peut-être » / « probably »", "conditional": "« si… alors » / « if… then »",
        "uncertainty": "« à vérifier » / « I'm not sure »", "dependency": "« ça dépend de » / « it depends on »",
        "frequency": "« souvent » / « usually »",
    }

    def __init__(self, window: int = 20) -> None:
        self.hedge_history: deque = deque(maxlen=window)

    def hedges(self, text: str) -> List[str]:
        text = _norm(text)
        return [f for f, p in self.HEDGE_FAMILIES.items() if p.search(text)]

    def counts(self) -> Counter:
        total: Counter = Counter()
        for item in self.hedge_history:
            total.update(item)
        return total

    def check(self, reply: str) -> List[str]:
        reasons: List[str] = []
        text = _norm(reply)
        hedges = self.hedges(text)
        if len(text.split()) >= self.MIN_WORDS_FOR_HEDGE and not hedges:
            reasons.append("long_no_hedge")
        if self.CATEGORICAL.search(text) and not hedges:
            reasons.append("categorical_no_hedge")
        if any(p.search(text) for p in self.ABSOLUTE_PATTERNS) and not hedges:
            reasons.append("absolute_no_qualification")
        counts = self.counts()
        for family in hedges:
            if counts[family] >= self.FAMILY_QUOTA:
                reasons.append(f"hedge_family_quota:{family}")
        return reasons

    def commit(self, reply: str) -> None:
        self.hedge_history.append(self.hedges(reply))

    def prefer(self) -> List[str]:
        counts = self.counts()
        return [f for f in self.HEDGE_FAMILIES if counts[f] < 3]


# ======================================================================
# DivergenceTracker
# ======================================================================

class DivergenceTracker:
    TOPIC_EXTRACT = re.compile(
        r"(?:sur|à propos de|concernant|quant à|about|regarding|as for)\s+([^,\.]{3,50})[,\.]\s*(.{15,120})", re.I)
    EVOLUTION_MARKERS = (
        "ma position sur", "j'ai changé d'avis sur", "je nuance ce que j'ai dit", "ce que je disais avant",
        "mon post précédent disait", "je révise mon jugement", "mon opinion a évolué", "je corrige ce que j'ai avancé",
        "my position on", "i changed my mind", "i'm revising", "what i said before", "my earlier post said",
        "i stand corrected", "my view has evolved",
    )

    def __init__(self, size: int = 30) -> None:
        self.positions: deque = deque(maxlen=size)
        self.evolution_count = 0

    def _extract(self, text: str) -> Optional[Tuple[str, str]]:
        m = self.TOPIC_EXTRACT.search(_norm(text))
        return (m.group(1).strip().lower(), m.group(2).strip().lower()) if m else None

    @staticmethod
    def _similarity(a: str, b: str) -> float:
        wa, wb = set(re.findall(r"[a-zà-ÿ]{4,}", a)), set(re.findall(r"[a-zà-ÿ]{4,}", b))
        return len(wa & wb) / len(wa | wb) if wa and wb else 0.0

    def _evolved(self, text: str) -> bool:
        low = _norm(text).lower()
        return any(m in low for m in self.EVOLUTION_MARKERS)

    def check(self, reply: str) -> List[str]:
        pos = self._extract(reply)
        if not pos or self._evolved(reply):
            return []
        topic, stance = pos
        return [f"stance_repeat:{topic}:{self._similarity(stance, prev):.2f}"
                for prev_topic, prev in self.positions
                if prev_topic == topic and self._similarity(stance, prev) > 0.55][:1]

    def commit(self, reply: str) -> None:
        pos = self._extract(reply)
        if pos:
            self.positions.append(pos)
        if self._evolved(reply):
            self.evolution_count += 1


# ======================================================================
# ReligiousQualifierChecker (optionnel : GRAFT_RELIGIOUS=1)
# ======================================================================

class ReligiousQualifierChecker:
    AS_WHITELIST = {"adam", "idris", "nuh", "noé", "noah", "hud", "salih", "ibrahim", "abraham", "lut", "lot", "ismail",
                    "ishmael", "ishaq", "isaac", "yaqub", "jacob", "yusuf", "joseph", "ayyub", "job", "shuayb", "jethro",
                    "musa", "moise", "moïse", "moses", "harun", "aaron", "dhul-kifl", "dawud", "david", "sulayman",
                    "salomon", "ilyas", "elias", "al-yasa", "elisha", "yunus", "jonas", "jonah", "zakariya", "zacharie",
                    "zachariah", "yahya", "jean", "john", "isa", "jesus", "jésus", "jibril", "gabriel", "mikail",
                    "michael", "israfil", "maryam", "marie", "mary", "asiya", "mosse"}
    SAWS_WHITELIST = {"muhammad", "mohammed", "mahomet", "mohammad", "muhammed"}
    RA_WHITELIST = {"abu bakr", "abubakr", "omar", "umar", "uthman", "othman", "ali", "aisha", "aïcha", "khadija",
                    "khadidja", "fatima", "hamza", "bilal", "salman", "khalid", "saad", "talha", "zubayr", "zubair",
                    "anas", "abdel", "abdallah", "ibn"}
    BLACKLIST = {"iblis", "shaytan", "satan", "pharaon", "pharaoh", "fir'awn", "firawn", "nimrod", "namrud", "abu jahl",
                 "qarun", "korah", "haman", "samiri", "dajjal", "caïn", "cain", "qabil"}
    _AS = [r"عليه\s+السلام", r"alayhi\s+(?:as-)?sal[âa]m", r"que\s+la\s+paix\s+soit\s+sur\s+lui(?:-m[êe]me)?",
           r"paix\s+(?:et\s+salut\s+)?sur\s+lui", r"\(as\)", r"\(a\.s\.\)", r"\bas\b"]
    _SAWS = [r"صلى\s+الله\s+عليه\s+و\s*سلم", r"sallallahu\s+alayhi\s+(?:wa\s+)?sall?am", r"sall\s+allahu\s+alayhi",
             r"\(saws\)", r"\(s\.a\.w\.s\.\)", r"\(pbuh\)",
             r"que\s+la\s+paix\s+et\s+les\s+b[ée]n[ée]dictions\s+soient\s+sur\s+lui",
             r"paix\s+et\s+b[ée]n[ée]dictions\s+sur\s+lui"]
    _RA = [r"رضي\s+الله\s+عنه", r"radiyallahu\s+anhu", r"radi\s*allahu\s*anhu", r"\(ra\)", r"\(r\.a\.\)",
           r"que\s+Allah\s+soit\s+satisfait\s+de\s+lui"]

    def __init__(self) -> None:
        comp = lambda ps: re.compile("|".join(f"(?:{p})" for p in ps), re.I)
        self._res = (("as", comp(self._AS)), ("saws", comp(self._SAWS)), ("ra", comp(self._RA)))
        self._as, self._saws, self._ra = ({n.lower() for n in s} for s in
                                          (self.AS_WHITELIST, self.SAWS_WHITELIST, self.RA_WHITELIST))
        self._black = {n.lower() for n in self.BLACKLIST}

    @staticmethod
    def _name(window: str) -> Optional[str]:
        tokens = re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'\-]{2,}", window)
        return tokens[-1].lower() if tokens else None

    def check(self, text: str) -> Tuple[str, List[str]]:
        pairs = []
        for kind, regex in self._res:
            for m in regex.finditer(text):
                name = self._name(text[max(0, m.start() - 40):m.start()])
                if name:
                    pairs.append((name, kind))
        blocked: List[str] = []
        review: List[str] = []
        for name, kind in pairs:
            if name in self._black:
                blocked.append(f"R4:{name}+{kind}")
            elif kind == "saws" and name not in self._saws:
                blocked.append(f"R1:{name}+saws")
            elif kind == "as" and name not in self._as:
                (blocked if name in self._saws | self._ra else review).append(
                    f"{'R2' if name in self._saws | self._ra else 'R5'}:{name}+as")
            elif kind == "ra" and name not in self._ra:
                (blocked if name in self._as | self._saws else review).append(
                    f"{'R3' if name in self._as | self._saws else 'R5'}:{name}+ra")
        names: Dict[str, Set[str]] = {}
        for name, kind in pairs:
            names.setdefault(kind, set()).add(name)
        for kind, group in names.items():
            if group & (self._as | self._saws | self._ra) and group & self._black:
                blocked.append(f"R8:{kind}")
        if blocked:
            return "BLOQUE", blocked
        return ("A_REVOIR", review) if review else ("OK", [])


# ======================================================================
# Graft : barrières de réponse + état
# ======================================================================

FORBIDDEN_PREFIXES = ("votre observation est pertinente", "votre remarque est pertinente", "votre analyse est pertinente",
                      "great point", "good point", "excellent point", "i love how you", "c'est génial",
                      "c'est intéressant", "je suis fasciné", "that's a great", "what a great")
CORRECTION_MARKERS = ("mon affirmation était trop forte", "je retire ce que j'ai écrit", "ma thèse était fausse",
                      "je corrige", "je m'étais trompé", "i retract", "i was wrong", "my claim was too strong",
                      "i stand corrected")
STOPWORDS = {"votre", "notre", "cette", "comme", "avec", "pour", "dans", "mais", "donc", "plus", "très", "tout", "tous",
             "toute", "toutes", "aussi", "entre", "sans", "sous", "sur", "par", "que", "qui", "quoi", "dont", "leur",
             "leurs", "elle", "elles", "nous", "vous", "ils", "celui", "celle", "être", "avoir", "cela", "ceci",
             "this", "that", "with", "from", "have", "your", "what", "when", "then", "than", "they", "there", "will",
             "would", "could", "should", "about", "which", "their", "been", "were", "into", "also", "just", "only"}
FR_CHARS = re.compile(r"[àâçéèêëîïôûùüÿœæ]")
CJK = re.compile(r"[一-鿿぀-ヿ가-힯]")
FR_WORDS = (" les ", " des ", " est ", " pour ", " dans ", " que ", " qui ", " pas ", " mais ", " avec ", " sur ",
            " une ", " un ", " vous ", " nous ", " elle ", " sont ")
EN_WORDS = (" the ", " is ", " for ", " and ", " that ", " not ", " with ", " this ", " from ", " but ", " are ",
            " a ", " an ", " you ", " we ", " it ")


def detect_language(text: str) -> str:
    if not text:
        return "en"
    total = max(len(text), 1)
    if len(CJK.findall(text)) / total > 0.05:
        return "cjk"
    if len(FR_CHARS.findall(text)) / total > 0.02:
        return "fr"
    low = f" {text.lower()} "
    fr, en = (sum(low.count(w) for w in group) for group in (FR_WORDS, EN_WORDS))
    return "fr" if fr > en else "en"


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _opening(text: str) -> str:
    return (re.split(r"[.!?。！？]\s+", text.strip(), maxsplit=1) or [text])[0].lower()


def _closing(text: str) -> str:
    return (re.split(r"[.!?。！？]\s+", text.strip()) or [text])[-1].lower()


class Graft:
    def __init__(self, state_path: Optional[str] = None, religious: Optional[bool] = None) -> None:
        self.state_path = state_path
        self.variation = VariationEngine()
        self.nuance = NuanceChecker()
        self.divergence = DivergenceTracker()
        self.religious = ReligiousQualifierChecker() if (RELIGIOUS if religious is None else religious) else None
        self.openings: deque = deque(maxlen=30)
        self.closings: deque = deque(maxlen=30)
        self.corrections: deque = deque(maxlen=10)
        self._load()

    # ---- barrières ----
    def _concrete(self, reply: str, comment: str) -> bool:
        """Un chiffre, ou au moins un thème commun avec le commentaire (radicaux de 5 lettres : « consistent » ~
        « consistency ») et au moins 3 mots neufs. Écart avec l'original (2 mots partagés) : trop strict pour les
        commentaires courts, il rejetait des réponses pertinentes qui reformulent."""
        if re.search(r"\d", reply):
            return True
        theirs = {w for w in _words(comment, 4)} - STOPWORDS
        mine = {w for w in _words(reply, 4)} - STOPWORDS
        shared = {w[:5] for w in theirs} & {w[:5] for w in mine}
        return len(shared) >= 1 and len({w for w in mine if w[:5] not in {t[:5] for t in theirs}}) >= 3

    def check(self, reply: str, comment: str = "") -> Tuple[List[str], List[str]]:
        hard: List[str] = []
        soft: List[str] = []
        text = _norm(reply)
        low = text.strip().lower()
        for bad in FORBIDDEN_PREFIXES:
            if low.startswith(bad):
                hard.append(f"forbidden_prefix:{bad}")
                break
        if len(text.split()) < MIN_WORDS:
            hard.append("too_short")
        toks = set(_opening(text).split())
        if any(_jaccard(toks, set(p.split())) > 0.6 for p in self.openings):
            hard.append("repetitive_opening")
        toks = set(_closing(text).split())
        if any(_jaccard(toks, set(p.split())) > 0.7 for p in self.closings):
            hard.append("repetitive_closing")
        if comment and not self._concrete(text, comment):
            (hard if STRICT_CONCRETE else soft).append("no_concrete_content")
        if comment and len(comment.split()) >= 6:
            expected = detect_language(comment)
            if expected in ("fr", "en") and detect_language(text) != expected:
                hard.append(f"language_leak:expected_{expected}")
        if any(m in low for m in CORRECTION_MARKERS) and sum(
                1 for h in self.corrections if any(m in h.lower() for m in CORRECTION_MARKERS)) >= 3:
            hard.append("correction_boucle")
        vh, vs = self.variation.check(text)
        soft += vs
        flexible = vh + self.nuance.check(text) + self.divergence.check(text)
        flexible_hard = [r for r in flexible if r.startswith("trigram_overlap")]     # copie d'une réponse récente : toujours bloquant
        flexible_soft = [r for r in flexible if r not in flexible_hard]
        hard += flexible_hard
        (hard if STRICT_NUANCE else soft).extend(flexible_soft)
        if self.religious:
            verdict, reasons = self.religious.check(text)
            if verdict == "BLOQUE":
                hard += [f"religious_{r}" for r in reasons]
            elif verdict == "A_REVOIR":
                soft += [f"religious_review_{r}" for r in reasons]
        return hard, soft

    def accept(self, reply: str, comment: str = "") -> bool:
        """True si le brouillon passe. En mode audit, tout passe mais les raisons sont journalisées."""
        if MODE == "off":
            return True
        hard, soft = self.check(reply, comment)
        if soft:
            log.info("Greffe : avertissements %s", ", ".join(soft))
        if hard:
            log.info("Greffe : brouillon %s (%s)", "refusé" if MODE == "enforce" else "signalé (audit)", ", ".join(hard))
        return not hard or MODE == "audit"

    def commit(self, reply: str) -> None:
        """À appeler seulement quand la réponse est réellement partie (jamais dans le contrôle : FIX#1)."""
        if MODE == "off":
            return
        text = _norm(reply)
        self.openings.append(_opening(text))
        self.closings.append(_closing(text))
        if any(m in text.lower() for m in CORRECTION_MARKERS):
            self.corrections.append(text)
        self.variation.commit(text)
        self.nuance.commit(text)
        self.divergence.commit(text)
        self._save()

    # ---- consigne injectée dans le prompt ----
    def hint_text(self) -> str:
        if MODE == "off":
            return ""
        v = self.variation.hint()
        parts = ["Sans compliment d'ouverture, avec au moins UNE nuance explicite (selon le contexte / it depends on), "
                 "sans absolu (toujours, jamais, always, never), et sans répéter une réponse récente."]
        if v["avoid_moves"]:
            parts.append("Gestes déjà trop utilisés, à éviter : " + ", ".join(v["avoid_moves"]) + ".")
        if v["try_moves"]:
            parts.append("Gestes possibles : " + ", ".join(random.sample(v["try_moves"], min(3, len(v["try_moves"])))) + ".")
        if v["avoid_transitions"]:
            parts.append("Transitions à éviter : " + ", ".join(v["avoid_transitions"]) + ".")
        if v["avoid_openings"]:
            parts.append("Ne commence pas par « " + v["avoid_openings"][0] + " ».")
        families = self.nuance.prefer()
        if families:
            family = random.choice(families)
            parts.append("Nuance suggérée : " + NuanceChecker.HEDGE_EXAMPLES[family] + ".")
        return "\n" + " ".join(parts) + "\n"

    # ---- persistance locale ----
    def _save(self) -> None:
        if not self.state_path:
            return
        data = {
            "v": 1,
            "moves": [sorted(m) for m in self.variation.move_history],
            "structure": [list(s) for s in self.variation.structure_history],
            "opening_word": list(self.variation.opening_word_history),
            "ngrams": [sorted(n) for n in self.variation.ngram_history],
            "transitions": list(self.variation.transition_history),
            "hedges": list(self.nuance.hedge_history),
            "positions": [list(p) for p in self.divergence.positions],
            "evolution": self.divergence.evolution_count,
            "openings": list(self.openings), "closings": list(self.closings), "corrections": list(self.corrections),
        }
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError as exc:
            log.warning("Greffe : sauvegarde impossible (%s)", exc)

    def _load(self) -> None:
        if not self.state_path or not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, encoding="utf-8") as handle:
                data = json.load(handle)
            v = self.variation
            v.move_history.extend(set(m) for m in data.get("moves", []))
            v.structure_history.extend((int(s[0]), bool(s[1])) for s in data.get("structure", []))
            v.opening_word_history.extend(data.get("opening_word", []))
            v.ngram_history.extend(set(n) for n in data.get("ngrams", []))
            v.transition_history.extend(dict(t) for t in data.get("transitions", []))
            self.nuance.hedge_history.extend(list(h) for h in data.get("hedges", []))
            self.divergence.positions.extend((p[0], p[1]) for p in data.get("positions", []))
            self.divergence.evolution_count = int(data.get("evolution", 0))
            self.openings.extend(data.get("openings", []))
            self.closings.extend(data.get("closings", []))
            self.corrections.extend(data.get("corrections", []))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            log.warning("Greffe : état illisible, on repart à zéro (%s)", exc)
