from pydantic import JsonValue


def greenhouse_job(job_id: int, **changes: JsonValue) -> dict[str, JsonValue]:
    job: dict[str, JsonValue] = {
        "id": job_id,
        "title": f"Gardener {job_id}",
        "absolute_url": f"https://jobs.example.com/orchard/{job_id}",
        "location": {"name": "Lisbon; Porto"},
        "company_name": "Example Orchard",
        "content": "&lt;p&gt;Grow things.&lt;/p&gt;",
        "first_published": "2026-03-02T09:00:00+00:00",
        "updated_at": "2026-03-03T09:00:00+00:00",
    }
    return {**job, **changes}
