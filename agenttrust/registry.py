"""Local Agent Card registry and dynamic, permission-enforcing discovery.

Inspired by A2A Agent Cards (not full A2A protocol compliance).
Advertised `skills` are strictly separated from enforceable `allow` permissions.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agenttrust.config import POLICY
from agenttrust.identity import Keyring


class AgentCard(BaseModel):
    """Registered agent profile with pinned public key and enforceable permissions."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    skills: list[str]
    allow: list[str]
    score: int = Field(ge=0, le=100)
    available: bool = True
    verified: bool = True
    key_id: str = Field(min_length=1)
    public_key_b64: str = Field(min_length=1)
    is_seed_data: bool = True


class CandidateDecision(BaseModel):
    """Recorded pass/fail discovery decision for a single candidate agent."""

    model_config = ConfigDict(frozen=True)

    agent_id: str
    name: str
    owner: str
    score: int
    available: bool
    verified: bool
    skills: list[str]
    allow: list[str]
    eligible: bool
    selected: bool
    reason_code: str
    reason: str


class DiscoveryResult(BaseModel):
    """Result of querying the registry for a skill and required permissions."""

    model_config = ConfigDict(frozen=True)

    status: Literal["OK", "NO_PARTNER"]
    skill: str
    required_permissions: list[str]
    selected_agent_id: str | None
    candidates: list[CandidateDecision]


def build_seed_agents(keyring: Keyring) -> list[AgentCard]:
    """Create the 4 baseline seed agent profiles with pinned Ed25519 keys."""
    specs = [
        {
            "id": "scout-1",
            "name": "Scout",
            "owner": "lab-green",
            "skills": ["quote.plan"],
            "allow": ["registry.query", "task.brief"],
            "score": 70,
            "key_id": "k-scout-1",
        },
        {
            "id": "calc-1",
            "name": "Calc",
            "owner": "lab-blue",
            "skills": ["quote.compare"],
            "allow": ["quotes.read", "packs.compute"],
            "score": 72,
            "key_id": "k-calc-1",
        },
        {
            "id": "spare-1",
            "name": "Spare",
            "owner": "lab-gold",
            "skills": ["quote.compare"],
            "allow": ["quotes.read", "packs.compute"],
            "score": 64,
            "key_id": "k-spare-1",
        },
        {
            "id": "check-1",
            "name": "Check",
            "owner": "lab-red",
            "skills": ["quote.audit"],
            "allow": ["quotes.read", "packs.enumerate"],
            "score": 88,
            "key_id": "k-check-1",
        },
    ]
    cards: list[AgentCard] = []
    for spec in specs:
        kid, pub_b64 = keyring.generate_for_agent(spec["id"], key_id=spec["key_id"])
        cards.append(
            AgentCard(
                id=spec["id"],
                name=spec["name"],
                owner=spec["owner"],
                skills=spec["skills"],
                allow=spec["allow"],
                score=spec["score"],
                available=True,
                verified=True,
                key_id=kid,
                public_key_b64=pub_b64,
                is_seed_data=True,
            )
        )
    return cards


def create_attacker_card(
    keyring: Keyring,
    *,
    agent_id: str,
    name: str,
    owner: str,
    skills: list[str],
    allow: list[str],
    score: int = 50,
    verified: bool = True,
) -> AgentCard:
    """Create a test-only attacker profile with its own Ed25519 keypair."""
    kid, pub_b64 = keyring.generate_for_agent(agent_id, key_id=f"k-{agent_id}")
    return AgentCard(
        id=agent_id,
        name=name,
        owner=owner,
        skills=skills,
        allow=allow,
        score=score,
        available=True,
        verified=verified,
        key_id=kid,
        public_key_b64=pub_b64,
        is_seed_data=True,
    )


def discover_candidates(
    agents: list[AgentCard],
    *,
    skill: str,
    required_permissions: list[str],
    excluded_ids: set[str] | None = None,
    excluded_owners: set[str] | None = None,
    min_score: int | None = None,
) -> DiscoveryResult:
    """Dynamically filter and rank qualified agents without hard-coded names."""
    excluded_ids = excluded_ids or set()
    excluded_owners = excluded_owners or set()
    threshold = POLICY.min_score if min_score is None else min_score

    req_perms = set(required_permissions)
    seen_ids: set[str] = set()
    prelim: list[tuple[AgentCard, bool, str, str]] = []
    eligible_cards: list[AgentCard] = []

    for card in agents:
        if card.id in seen_ids:
            raise ValueError(f"Duplicate agent id in registry discovery: {card.id!r}")
        seen_ids.add(card.id)
        if not card.verified:
            prelim.append((card, False, "unverified", "Registration is not verified."))
        elif card.id in excluded_ids:
            prelim.append((card, False, "excluded_this_run", "Excluded for this run after prior failure."))
        elif not card.available:
            prelim.append((card, False, "unavailable", "Agent is currently offline or disabled."))
        elif skill not in card.skills:
            prelim.append((card, False, "wrong_skill", f"Lacks required skill {skill!r}."))
        elif not req_perms.issubset(set(card.allow)):
            missing = sorted(req_perms - set(card.allow))
            prelim.append((card, False, "missing_permission", f"Missing permission(s): {', '.join(missing)}."))
        elif card.owner in excluded_owners:
            prelim.append((card, False, "owner_conflict", f"Owner {card.owner!r} already holds another role."))
        elif card.score < threshold:
            prelim.append((card, False, "low_score", f"Score {card.score} is below minimum {threshold}."))
        else:
            prelim.append((card, True, "eligible_backup", "Qualified backup candidate."))
            eligible_cards.append(card)

    eligible_cards.sort(key=lambda c: (-c.score, c.id))
    selected_id = eligible_cards[0].id if eligible_cards else None

    decisions: list[CandidateDecision] = []
    for card, is_elig, code, reason in prelim:
        is_sel = is_elig and card.id == selected_id
        if is_sel:
            code = "selected"
            reason = f"Highest eligible score ({card.score}) with required skill and permissions."
        decisions.append(
            CandidateDecision(
                agent_id=card.id,
                name=card.name,
                owner=card.owner,
                score=card.score,
                available=card.available,
                verified=card.verified,
                skills=list(card.skills),
                allow=list(card.allow),
                eligible=is_elig,
                selected=is_sel,
                reason_code=code,
                reason=reason,
            )
        )

    # Order decisions with selected first, then eligible backups by score DESC, then rejected
    decisions.sort(key=lambda d: (not d.selected, not d.eligible, -d.score, d.agent_id))

    return DiscoveryResult(
        status="OK" if selected_id else "NO_PARTNER",
        skill=skill,
        required_permissions=list(required_permissions),
        selected_agent_id=selected_id,
        candidates=decisions,
    )
