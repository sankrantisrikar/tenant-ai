#!/usr/bin/env python3
"""Load synthetic notes for two invented tenants. All names and numbers are made up."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402
from app.config import Settings  # noqa: E402
from app.guardrails import detect_injection  # noqa: E402

DATA = {
    "tenant_alder": [
        ("Renewal call notes", "The Alder renewal is due on 14 March. The buyer asked for a "
         "12 month term. Send the draft to pat.lee@alder.example or call 415-555-0134."),
        ("Support summary", "Three tickets were opened about slow exports. The fix shipped in "
         "release 4.2. Refund went to card 4111 1111 1111 1111."),
    ],
    "tenant_birch": [
        ("Onboarding checklist", "Birch onboarding starts with a kickoff meeting. The warehouse "
         "team needs badge access. Contact sam.ortiz@birch.example for the schedule."),
        ("Vendor notes", "The pallet vendor raised prices by 4 percent. Tax id on file is "
         "123-45-6789. Review the contract in June."),
    ],
}

if __name__ == "__main__":
    settings = Settings()
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    for tenant_id, notes in DATA.items():
        repo = db.TenantRepository(conn, tenant_id)
        for title, content in notes:
            repo.add_document(title, content, "seed-script", detect_injection(content))
        print(f"{tenant_id}: {len(notes)} documents")
    conn.close()
