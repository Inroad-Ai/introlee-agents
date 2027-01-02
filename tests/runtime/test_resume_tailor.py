"""Resume Tailor: for one role, how the resume meets each requirement, with
evidence, and edits to the resume's own lines. An edit whose "before" is not
on the resume word for word is dropped: nothing is made up."""

from __future__ import annotations

import copy
import uuid
from typing import Any

import pytest

from app.agents.resume_tailor import agent as tailor
from app.tailor import service

INPUT = {
    "company": {"name": "Acme", "what_it_does": "Rockets"},
    "role": {"title": "Platform Engineer", "skills": ["Go", "Postgres"]},
    "roles": ["Platform Engineer"],
    "resume": {
        "summary": "Backend engineer.",
        "skills": ["Python", "Postgres"],
        "work_history": [
            {
                "company": "Globex",
                "title": "Engineer",
                "description": "Rebuilt the ingest pipeline.",
            }
        ],
        "projects": [],
    },
}


def _tailoring() -> tailor.Tailoring:
    return tailor.Tailoring(
        requirements=[
            tailor.Requirement(req="Postgres", you="Strong", evidence="Skills list: Postgres"),
            tailor.Requirement(req="Go", you="Missing", evidence="Not on the resume"),
        ],
        changes=[
            tailor.Change(
                where="Globex",
                before="Rebuilt the ingest pipeline.",
                after="Rebuilt the Postgres ingest pipeline.",
            ),
            tailor.Change(where="Globex", before="Led a team of 40.", after="Led 40 engineers."),
        ],
    )


def test_an_edit_to_a_line_the_resume_does_not_have_is_dropped():
    kept = tailor.ground(_tailoring(), INPUT)
    assert [c.before for c in kept.changes] == ["Rebuilt the ingest pipeline."]
    assert len(kept.requirements) == 2


class _Api:
    async def tailor_input(self, user_id, goal_id, company_id, role):
        return INPUT


async def test_the_job_keeps_its_result_for_that_person_only(redis):
    user, job = uuid.uuid4(), uuid.uuid4().hex

    async def write(data: dict[str, Any]) -> tailor.Tailoring:
        return _tailoring()

    await service.queued(redis, job_id=job, user_id=user)
    await service.run(
        redis,
        _Api(),
        write,
        job_id=job,
        user_id=user,
        goal_id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        role=None,
    )

    done = await service.read(redis, job_id=job, user_id=user)
    assert done["status"] == "done"
    assert done["result"]["role"] == "Platform Engineer"
    assert [c["after"] for c in done["result"]["changes"]] == [
        "Rebuilt the Postgres ingest pipeline."
    ]
    assert await service.read(redis, job_id=job, user_id=uuid.uuid4()) is None


async def test_tailoring_shows_each_step_as_it_happens(redis):
    user, job = uuid.uuid4(), uuid.uuid4().hex

    async def write(data: dict[str, Any]) -> tailor.Tailoring:
        return _tailoring()

    await service.queued(redis, job_id=job, user_id=user)
    await service.run(
        redis,
        _Api(),
        write,
        job_id=job,
        user_id=user,
        goal_id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        role=None,
    )

    done = await service.read(redis, job_id=job, user_id=user)
    steps = done["steps"]
    assert [s["state"] for s in steps] == ["done"] * len(steps)
    assert steps[0]["detail"] == "Platform Engineer at Acme, 2 skills listed"
    assert steps[-1]["detail"] == "kept 1 of 2 edits: the other is not on your resume"


class _Changing:
    """An inroad-api whose resume, role or company text can change between two visits."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = copy.deepcopy(INPUT)

    async def tailor_input(self, user_id, goal_id, company_id, role):
        return self.data


class _Visits:
    def __init__(self, redis: Any) -> None:
        self.redis, self.api, self.written = redis, _Changing(), 0
        self.user, self.goal, self.company = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def write(self, data: dict[str, Any]) -> tailor.Tailoring:
        self.written += 1
        return _tailoring()

    async def open(self, **other: uuid.UUID) -> dict[str, Any]:
        job, who = uuid.uuid4().hex, other.get("user", self.user)
        await service.run(
            self.redis,
            self.api,
            self.write,
            job_id=job,
            user_id=who,
            goal_id=self.goal,
            company_id=other.get("company", self.company),
            role=None,
        )
        found = await service.read(self.redis, job_id=job, user_id=who)
        assert found is not None and found["status"] == "done"
        return dict(found["result"])


async def test_opening_it_again_shows_the_same_version_without_writing(redis):
    visits = _Visits(redis)
    first = await visits.open()
    visits.api.data["company"]["what_it_does"] = "Makes rockets"

    assert await visits.open() == first
    assert visits.written == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data["resume"]["skills"].append("Go"),
        lambda data: data["role"].update(title="Data Engineer"),
    ],
)
async def test_a_new_resume_or_role_is_written_again(redis, change):
    visits = _Visits(redis)
    await visits.open()
    change(visits.api.data)
    await visits.open()

    assert visits.written == 2


async def test_a_kept_version_is_for_one_person_and_one_job(redis):
    visits = _Visits(redis)
    await visits.open()
    await visits.open(user=uuid.uuid4())
    await visits.open(company=uuid.uuid4())

    assert visits.written == 3


async def test_a_deleted_account_keeps_no_version(redis):
    visits = _Visits(redis)
    await visits.open()
    await service.forget(redis, visits.user)
    await visits.open()

    assert visits.written == 2
