"""Combine what the detector and the species classifier say about one subject.

The decision rules and thresholds are those of SpeciesNet 5.0.7
(https://github.com/google/cameratrapai, Copyright 2024 Google LLC, Apache
License 2.0), rewritten for numpy without its dependencies.

Labels look like "id;class;order;family;genus;species;common name".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

import numpy as np

BLANK = "f1856211-cfb7-4a5b-9158-c0f72fd09ee6;;;;;;blank"
ANIMAL = "1f689929-883d-4dae-958c-3d57ab5b6c16;;;;;;animal"
HUMAN = "990ae9dd-7a59-4344-afcb-1b7b21368000;mammalia;primates;hominidae;homo;sapiens;human"
VEHICLE = "e2895ed5-780b-48f6-8a11-9e27cb594511;;;;;;vehicle"
UNKNOWN = "f2efdae9-efb8-48fb-8a91-eccf79ab4ffb;" + ";".join(["no cv result"] * 6)

# How many of class, order, family, genus and species name a taxon at each level.
_LEVELS = {"genus": 4, "family": 3, "order": 2, "class": 1, "kingdom": 0}
_ROLLUP_THRESHOLD = 0.65
# SpeciesNet only adds up its best guesses, and the thresholds are made for that. With
# all labels, the many birds together turn a turtle, for which it has few, into a "bird".
_GUESSES = 5


class Answer(NamedTuple):
    """One decision: a label, how sure it is, and which rule made it."""

    label: str
    score: float
    source: str


def taxon(label: str) -> str:
    """The "class;order;family;genus;species" part of a label."""
    return ";".join(label.split(";")[1:6])


class Ensemble:
    """SpeciesNet's decision rules for one model's labels."""

    def __init__(
        self, labels: list[str], taxonomy: Iterable[str], geofence: dict[str, Any]
    ) -> None:
        self.labels = labels
        self._geofence = geofence
        known = {taxon(label): label for label in taxonomy}
        for label in (BLANK, VEHICLE, UNKNOWN):
            known.pop(taxon(label), None)
        known |= {taxon(label): label for label in (HUMAN, ANIMAL)}
        # Per level: the taxa, and for every classifier label which one it is in.
        self._levels: dict[str, tuple[list[str], np.ndarray]] = {}
        for level, depth in _LEVELS.items():
            above = [self._ancestor(label, depth, known) for label in labels]
            taxa = sorted({label for label in above if label})
            position = {label: i for i, label in enumerate(taxa)}
            index = [position.get(label, len(taxa)) for label in above]
            self._levels[level] = (taxa, np.array(index, dtype=np.int64))

    @staticmethod
    def _ancestor(label: str, depth: int, known: dict[str, str]) -> str | None:
        parts = label.split(";")[1:6]
        if depth == 0:
            return known.get(";;;;") if parts[0] or label == ANIMAL else None
        if not parts[depth - 1]:
            return None
        return known.get(";".join(parts[:depth] + [""] * (5 - depth)))

    def decide(
        self,
        detected: str | None,
        confidence: float,
        scores: np.ndarray,
        country: str | None = None,
        region: str | None = None,
    ) -> Answer:
        """Decide what a subject is.

        `detected` is the detector's class ("animal", "human" or "vehicle"),
        `scores` the classifier's probability of every label.
        """
        guesses = np.argsort(-scores, kind="stable")[:_GUESSES]
        best = int(guesses[0])
        top, score = self.labels[best], float(scores[best])
        likely = np.zeros_like(scores)
        likely[guesses] = scores[guesses]

        if detected == "human":
            if confidence > 0.7:
                return Answer(HUMAN, confidence, "detector")
            if confidence > 0.2 and top in (HUMAN, VEHICLE) and score > 0.5:
                return Answer(HUMAN, score, "classifier")
        elif detected == "vehicle":
            if confidence > 0.2 and top == HUMAN and score > 0.5:
                return Answer(HUMAN, score, "classifier")
            if confidence > 0.7:
                return Answer(VEHICLE, confidence, "detector")
            if confidence > 0.2 and top == VEHICLE and score > 0.4:
                return Answer(VEHICLE, score, "classifier")

        if top == BLANK:
            if score > 0.99 or (score > 0.5 and confidence < 0.2):
                return Answer(BLANK, score, "classifier")
        elif top not in (HUMAN, VEHICLE) and (
            score > 0.8 or (score > 0.65 and detected == "animal" and confidence > 0.2)
        ):
            if not self.excluded(top, country, region):
                return Answer(top, score, "classifier")
            # Not found in this region: the best relatives that are.
            levels = ("family", "order", "class", "kingdom")
            found = self._roll_up(likely, levels, score - 1e-10, country, region)
            if found:
                return found._replace(source=f"classifier+geofence+{found.source}")
            return Answer(UNKNOWN, score, "classifier+geofence+rollup_failed")

        found = self._roll_up(likely, tuple(_LEVELS), _ROLLUP_THRESHOLD, country, region)
        if found:
            return found._replace(source=f"classifier+{found.source}")
        if detected == "animal" and confidence > 0.5:
            return Answer(ANIMAL, confidence, "detector")
        return Answer(UNKNOWN, score, "classifier")

    def _roll_up(
        self,
        scores: np.ndarray,
        levels: tuple[str, ...],
        threshold: float,
        country: str | None,
        region: str | None,
    ) -> Answer | None:
        """The most precise taxon whose best guesses together score above `threshold`."""
        for level in levels:
            taxa, index = self._levels[level]
            totals = np.bincount(index, weights=scores, minlength=len(taxa) + 1)[:-1]
            for i in np.argsort(-totals, kind="stable"):
                if totals[i] <= threshold:
                    break
                if not self.excluded(taxa[i], country, region):
                    return Answer(taxa[i], float(totals[i]), f"rollup_to_{level}")
        return None

    def excluded(self, label: str, country: str | None, region: str | None) -> bool:
        """Whether a taxon is known not to live in a country (ISO alpha-3) or region."""
        rules = self._geofence.get(taxon(label))
        if not country or not rules:
            return False
        if allowed := rules.get("allow"):
            if country not in allowed:
                return True
            if region and allowed[country] and region not in allowed[country]:
                return True
        blocked = rules.get("block") or {}
        if country in blocked:
            return not blocked[country] or region in blocked[country]
        return False
