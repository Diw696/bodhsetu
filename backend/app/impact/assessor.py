"""Deterministic impact assessment: does this verified change apply to this person?

No model is involved. The verdict comes from four inputs only: the extracted
affected groups, the extracted conditions, the person's profile (signup
fields plus facts they confirmed), and whether the evidence verified.

* ``DIRECT_IMPACT``          -- the change names the person's group, every
                                condition is met by a known fact, evidence verified.
* ``POSSIBLE_IMPACT``        -- the group matches but a condition is unknown, the
                                group is only mentioned, or the change reaches the
                                person through an intermediary.
* ``NO_DEMONSTRATED_IMPACT`` -- the text limits it to another group or place, a
                                confirmed fact rules it out, or it is administrative.
* ``INSUFFICIENT_EVIDENCE``  -- the match is uncertain, the evidence did not
                                verify, or the text does not say whom it affects.

Rules kept throughout: a missing fact is UNKNOWN, never "no"; occupation never
implies land, income or family facts; signup income is not family income.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.impact.lexicon import is_subject, label_of, occupation_groups
from backend.app.impact.schemas import ChangeImpact, FactUse, ImpactAssessment, ImpactCondition
from backend.app.persona.facts import FACTS, describe_fact
from backend.app.persona.rules import Known, known_values
from rag_module.personalization import occupation_key

__all__ = ["ASSESSOR_VERSION", "Person", "assess", "inputs_hash", "NO_DEMONSTRATED_WORDING"]

ASSESSOR_VERSION = "impact-assess-3"
NO_DEMONSTRATED_WORDING = "The reviewed policy text does not show this provision applying to your current profile."

#: Groups that are the *subject of a condition*, not an occupation to match.
_CONDITION_SUBJECTS = {"nri", "govt_employee", "professional", "taxpayer"}

_PROFILE_QUESTIONS = {
    "state": ("State", "Which state do you live in? (My profile)"),
    "primary_occupation": ("Occupation", "What is your main occupation? (My profile)"),
    "district": ("District", "Which district do you live in? (My profile)"),
    "residence_area": ("Rural or urban", "Do you live in a rural or an urban area? (My profile)"),
}


class Person:
    """What is known about one person: signup profile plus confirmed facts."""

    def __init__(self, profile: Mapping[str, str], confirmed: Mapping[str, str]) -> None:
        self.profile = {k: str(v) for k, v in (profile or {}).items() if v}
        self.confirmed = {k: str(v) for k, v in (confirmed or {}).items() if v not in (None, "")}
        self.known: Dict[str, Known] = known_values(self.confirmed, self.profile)
        occ = self.profile.get("primary_occupation")
        self.occupation = occupation_key(self.profile) if occ else None
        self.groups = occupation_groups(self.occupation) if self.occupation else []

    def fact_uses(self) -> List[FactUse]:
        uses = []
        for key in ("primary_occupation", "state", "district", "residence_area", "age_group"):
            if key in self.profile:
                uses.append(FactUse(key=key, label=key.replace("_", " ").capitalize(),
                                    display=self.profile[key], source="signup"))
        for key, value in self.confirmed.items():
            spec = FACTS.get(key)
            uses.append(FactUse(key=key, label=spec.label if spec else key,
                                display=describe_fact(key, value), source="confirmed"))
        return uses

    def snapshot(self) -> Dict[str, Any]:
        return {"profile": dict(sorted(self.profile.items())), "confirmed": dict(sorted(self.confirmed.items()))}


def inputs_hash(impact: ChangeImpact, person: Person) -> str:
    """Changes when the evidence, the extraction, the profile or the rules change."""
    payload = json.dumps({"impact": impact.model_dump(exclude={"summary"}), "person": person.snapshot(),
                          "assessor": ASSESSOR_VERSION}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _span(known: Known) -> Tuple[Optional[float], Optional[float]]:
    if known.value is not None:
        try:
            v = float(known.value)
            return v, v
        except ValueError:
            return None, None
    return known.low, known.high


def _evaluate(condition: ImpactCondition, person: Person) -> Tuple[str, Optional[str], Optional[str]]:
    """``(met|not_met|unknown, matched-fact text, source)`` for one condition."""
    op, value = condition.test.get("op"), condition.test.get("value")
    if condition.fact in ("state", "district", "residence_area"):
        mine = person.profile.get(condition.fact)
        if not mine:
            return "unknown", None, None
        wanted = value if isinstance(value, list) else [value]
        hit = any(mine.strip().lower() == str(w).lower() or str(w).lower() in mine.lower() for w in wanted)
        return ("met" if hit else "not_met"), f"{condition.fact}={mine}", "signup"
    known = person.known.get(condition.fact)
    if known is None:
        return "unknown", None, None
    source = "confirmed" if condition.fact in person.confirmed else "signup"
    shown = f"{condition.fact}={known.display(condition.fact) if condition.fact in FACTS else known.value}"
    if op == "eq":
        if known.value is None:
            return "unknown", None, None
        return ("met" if str(known.value).lower() == str(value).lower() else "not_met"), shown, source
    low, high = _span(known)
    if low is None and high is None:
        return "unknown", None, None
    if op == "between":
        lo, hi = value
        if low is not None and high is not None and lo <= low and high <= hi:
            return "met", shown, source
        if (high is not None and high < lo) or (low is not None and low > hi):
            return "not_met", shown, source
        return "unknown", None, None
    limit = float(value)
    tests = {
        "lte": (lambda: high is not None and high <= limit, lambda: low is not None and low > limit),
        "gte": (lambda: low is not None and low >= limit, lambda: high is not None and high < limit),
        "gt": (lambda: low is not None and low > limit, lambda: high is not None and high <= limit),
    }
    if op not in tests:
        return "unknown", None, None
    yes, no = tests[op]
    return ("met" if yes() else "not_met" if no() else "unknown"), shown, source


def _missing(fact: str) -> Dict[str, Any]:
    if fact in _PROFILE_QUESTIONS:
        label, question = _PROFILE_QUESTIONS[fact]
        return {"key": fact, "label": label, "question": question, "kind": "profile", "choices": []}
    spec = FACTS.get(fact)
    if spec is None:
        return {"key": fact, "label": fact, "question": f"Tell us: {fact}", "kind": "choice", "choices": []}
    return {"key": spec.key, "label": spec.label, "question": spec.question, "kind": spec.kind,
            "choices": list(spec.choices)}


def assess(impact: ChangeImpact, person: Person, *, scheme_groups: Sequence[str] = ()) -> ImpactAssessment:
    """The verdict, its reason in plain words, and what it rested on."""
    matched: List[str] = []
    missing: List[Dict[str, Any]] = []
    evidence_ids: List[str] = [e.id for e in impact.evidence if e.verified]
    confirmed_values = {describe_fact(k, v): f"your confirmed {FACTS[k].label.lower()}"
                        for k, v in person.confirmed.items() if k in FACTS}

    def done(verdict: str, reason: str, path: str = "none") -> ImpactAssessment:
        model_reason = reason
        for shown, name in confirmed_values.items():
            model_reason = model_reason.replace(shown, name)
        return ImpactAssessment(
            row_id=impact.row_id, base_version_id=impact.base_version_id,
            compare_version_id=impact.compare_version_id, document_id=impact.document_id,
            verdict=verdict, reason=reason, model_reason=model_reason, matched_facts=matched,
            missing_facts=missing, evidence_ids=evidence_ids, path=path,
            inputs_hash=inputs_hash(impact, person), assessment_version=ASSESSOR_VERSION,
            assessed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    # 1. Evidence first: nothing is concluded from a passage that did not verify.
    if impact.uncertain_match:
        return done("INSUFFICIENT_EVIDENCE", "The two versions' passages may not be the same provision, "
                                             "so this change is not confirmed.")
    if not evidence_ids:
        return done("INSUFFICIENT_EVIDENCE", "The changed text could not be pinned to its page, "
                                             "so no conclusion is drawn from it.")
    if impact.tier == "minor" or impact.change_type == "INFORMATIONAL":
        return done("NO_DEMONSTRATED_IMPACT", "This is a wording, reference or revision-date update. "
                    + NO_DEMONSTRATED_WORDING)

    # 2. Place: a provision limited to other states does not reach this person.
    state_cond = next((c for c in impact.conditions if c.fact == "state"), None)
    soft_state: Optional[str] = None
    if state_cond is not None:
        outcome, shown, _ = _evaluate(state_cond, person)
        places = ", ".join(state_cond.test["value"][:4])
        if outcome == "not_met" and not state_cond.strict:
            matched.append(shown)
            soft_state = (f"The passage around this change names {places}, not {person.profile.get('state')}; "
                          "the text does not make clear whether this part is limited to them.")
        elif outcome == "not_met":
            matched.append(shown)
            return done("NO_DEMONSTRATED_IMPACT",
                        f"This part names {places}; your profile says {person.profile.get('state')}. "
                        + NO_DEMONSTRATED_WORDING)
        elif outcome == "met":
            matched.append(shown)
        else:
            missing.append(_missing("state"))

    if impact.change_type == "ADMINISTRATIVE":
        return done("NO_DEMONSTRATED_IMPACT", "This changes which office handles the scheme, not what anyone "
                    "receives or must do. " + NO_DEMONSTRATED_WORDING)

    # 3. Who: the groups the changed sentences name.
    citizen = [g for g in impact.affected_groups if g.role != "intermediary" and g.group not in _CONDITION_SUBJECTS]
    keys_direct = {g.group for g in citizen if g.role == "direct"}
    keys_mentioned = {g.group for g in citizen if g.role == "mentioned"}
    if "beneficiary" in keys_direct | keys_mentioned:
        # "Beneficiaries" are whoever qualifies for the scheme: being a farmer
        # does not make someone a beneficiary, so this is never a direct match.
        keys_mentioned |= set(scheme_groups)
    intermediaries = [g for g in impact.affected_groups if g.role == "intermediary"]
    named = ", ".join(dict.fromkeys(label_of(k).lower() for k in (keys_direct | keys_mentioned) if k != "beneficiary"))

    if not citizen and not intermediaries:
        about = ", ".join(label_of(k).lower() for k in scheme_groups) or "its readers"
        return done("INSUFFICIENT_EVIDENCE", f"The changed text does not say whom it applies to (the document is "
                                             f"mainly about {about}), so its effect on you cannot be established.")

    if person.occupation is None:
        missing.append(_missing("primary_occupation"))
        return done("POSSIBLE_IMPACT", f"This change concerns {named or 'people the scheme serves'}; your occupation "
                                        "is not in your profile, so it cannot be matched yet.", "mentioned")

    mine = set(person.groups)
    matched_direct = mine & keys_direct
    matched_any = mine & (keys_direct | keys_mentioned)
    if matched_any:
        matched.append(f"occupation={person.profile.get('primary_occupation')}")
    else:
        scheme_mine = mine & set(scheme_groups)
        operative = is_subject(" ".join(e.quote for e in impact.evidence if "change" in e.supports))
        dated = impact.change_type != "DEADLINE" or any(
            d.kind in ("deadline", "effective", "temporary_extension") for d in impact.dates)
        if intermediaries and scheme_mine and (impact.change_type in ("OTHER", "INFORMATIONAL")
                                               or not operative or not dated):
            # An intermediary is named but the text does not say what changes for anyone
            # (measured: district-to-bank table rows of a Lead Bank circular). Never notified.
            return done("INSUFFICIENT_EVIDENCE", f"This names {intermediaries[0].label.lower()}, but the changed "
                        "text does not say what changes for the people they serve.", "indirect")
        if intermediaries and scheme_mine:
            inter = intermediaries[0]
            return done("POSSIBLE_IMPACT", f"This changes what {inter.label.lower()} must do in running a scheme for "
                        f"{', '.join(label_of(k).lower() for k in scheme_mine)}. It can reach you only through them; "
                        "it does not set a rule for you directly.", "indirect")
        if citizen:
            return done("NO_DEMONSTRATED_IMPACT", f"This provision concerns {named}; your profile says "
                        f"{person.profile.get('primary_occupation')}. " + NO_DEMONSTRATED_WORDING)
        return done("NO_DEMONSTRATED_IMPACT", f"This changes what {intermediaries[0].label.lower()} do, for people "
                    "outside your profile's group. " + NO_DEMONSTRATED_WORDING)

    # 4. Conditions: each decided only by a known fact.
    results = []
    for c in impact.conditions:
        if c.fact == "state":
            continue
        outcome, shown, source = _evaluate(c, person)
        results.append((c, outcome))
        if shown:
            matched.append(shown + (" (confirmed)" if source == "confirmed" else ""))
        if outcome == "unknown":
            missing.append(_missing(c.fact))
    failed = [c for c, o in results if o == "not_met"]
    unknown = [c for c, o in results if o == "unknown"]
    state_unknown = state_cond is not None and any(m["key"] == "state" for m in missing)
    excluding = impact.change_type in ("EXCLUSION", "RESTRICTION")

    if excluding and soft_state and not failed:
        return done("POSSIBLE_IMPACT", soft_state, "direct")
    if excluding:
        if failed:
            return done("NO_DEMONSTRATED_IMPACT", f"This {('exclusion' if impact.change_type == 'EXCLUSION' else 'restriction')} "
                        f"covers: {failed[0].label.lower()}. Your details say that does not apply. "
                        + NO_DEMONSTRATED_WORDING, "direct")
        if unknown or state_unknown:
            wanted = unknown[0].label.lower() if unknown else "people in the named states"
            return done("POSSIBLE_IMPACT", f"This {impact.change_type.lower()} concerns {named} and applies only where: "
                        f"{wanted}. Your profile does not say whether that is true for you.", "direct")
        if matched_direct and impact.tier != "needs_review":
            return done("DIRECT_IMPACT", f"This {impact.change_type.lower()} applies to {named}"
                        + (f" where {results[0][0].label.lower()}" if results else "")
                        + ", and your details match.", "direct")
        return done("POSSIBLE_IMPACT", f"The changed text mentions {named} but does not establish that the "
                                        "rule applies to you.", "mentioned")

    if failed:
        return done("NO_DEMONSTRATED_IMPACT", f"This change applies where: {failed[0].label.lower()}. Your details "
                    "say otherwise. " + NO_DEMONSTRATED_WORDING, "direct")
    if unknown or state_unknown:
        wanted = unknown[0].label.lower() if unknown else "your state is one of those named"
        return done("POSSIBLE_IMPACT", f"This change concerns {named}, but it depends on whether {wanted}, "
                                        "which your profile does not say yet.", "direct")
    if soft_state:
        return done("POSSIBLE_IMPACT", soft_state, "direct")
    unclear = impact.tier == "needs_review" or impact.change_type == "OTHER"
    if matched_direct and unclear:
        return done("POSSIBLE_IMPACT", f"The wording about {named} changed, but whether its meaning changed "
                                        "needs a closer look, so it is not treated as a confirmed effect.", "direct")
    if matched_direct:
        return done("DIRECT_IMPACT", f"This change applies to {named}"
                    + (f" in {person.profile.get('state')}" if state_cond is not None else "")
                    + ", and your profile matches every condition the text states.", "direct")
    return done("POSSIBLE_IMPACT", f"The changed text mentions {named} but does not establish that it applies "
                                    "to you.", "mentioned")
