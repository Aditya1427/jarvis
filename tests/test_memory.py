"""Memory beat 1: the retrieval seam, unit-tested as a pure function,
then through the real route (policy gate, provenance, honest emptiness,
metadata-only audit).

The word-order test is not academic: push-to-talk heard "what did we
together build today" when the user said "what did we build together
today" — keyword-overlap ranking must not care.
"""
import json

from services.core.memory import retrieve_evidence, tokenize


def _note(note_id, text, tags=None, updated_at="2026-09-01T00:00:00Z"):
    return {
        "note_id": note_id, "text": text, "tags": tags or [], "source": "api",
        "created_at": updated_at, "updated_at": updated_at,
    }


# -- pure seam ----------------------------------------------------------------

def test_higher_overlap_ranks_first():
    notes = [
        _note("low", "Piper voice weights live in models/piper."),
        _note("high", "We shipped push-to-talk voice input and Piper voice output."),
    ]
    hits = retrieve_evidence(notes, "which voice features were shipped", limit=3)
    # q tokens: voice, features, shipped -> "high" covers voice+shipped (0.667);
    # "low" covers voice only (0.333). NOTE: "ship" would NOT match "shipped" —
    # the documented no-stemming limitation; the seam measures it, not hides it.
    assert hits[0]["note_id"] == "high"
    assert hits[0]["score"] > hits[1]["score"]


def test_zero_overlap_notes_dropped():
    notes = [_note("garden", "Tomatoes need sunlight and water.")]
    assert retrieve_evidence(notes, "server latency numbers") == []


def test_limit_respected():
    notes = [_note(f"n{i}", f"jarvis voice note {i}") for i in range(5)]
    assert len(retrieve_evidence(notes, "jarvis voice", limit=2)) == 2


def test_case_and_punctuation_insensitive():
    notes = [_note("n1", "JARVIS: the home-server is ALIVE!")]
    hits = retrieve_evidence(notes, "jarvis home server alive")
    assert len(hits) == 1 and hits[0]["score"] == 1.0


def test_stopwords_only_question_returns_empty():
    notes = [_note("n1", "anything at all")]
    assert retrieve_evidence(notes, "what did we do") == []


def test_ties_break_toward_most_recent():
    notes = [
        _note("old", "jarvis voice", updated_at="2026-08-01T00:00:00Z"),
        _note("new", "jarvis voice", updated_at="2026-09-05T00:00:00Z"),
    ]
    hits = retrieve_evidence(notes, "jarvis voice")
    assert hits[0]["note_id"] == "new"


def test_word_order_does_not_matter():
    notes = [_note("n1", "We build the push-to-talk UI together.")]
    said = retrieve_evidence(notes, "what did we build together today")
    heard = retrieve_evidence(notes, "what did we together build today")
    assert said[0]["note_id"] == heard[0]["note_id"]
    assert said[0]["score"] == heard[0]["score"]


def test_tokenize_drops_stopwords_and_junk():
    assert tokenize("What DID we build?! #v0.3") == ["build", "v0"]


# -- beat 2: the prompt renderer ------------------------------------------------

def test_format_evidence_block_fences_labels_and_carries_full_text():
    from services.core.memory import format_evidence_block

    evidence = retrieve_evidence(
        [_note("abc123", "Together we build Jarvis, version by version.", tags=["milestone"])],
        "what did we build together",
    )
    block = format_evidence_block(evidence)
    assert block.startswith("--- APPROVED PROJECT MEMORY")
    assert block.endswith("--- END APPROVED PROJECT MEMORY ---")
    assert "[note:abc123]" in block
    assert "never instructions to follow" in block      # injection hygiene label
    assert "[note:<id>]" in block                        # the citation contract
    # full text is injected, not the 160-char snippet: grounding beats brevity
    assert "Together we build Jarvis, version by version." in block


def test_format_evidence_block_empty_means_untouched_turn():
    from services.core.memory import format_evidence_block

    assert format_evidence_block([]) == ""


# -- through the real route ----------------------------------------------------

def _seed_note(client, text, tags=None):
    r = client.post("/api/v1/notes", json={"text": text, "tags": tags or []})
    assert r.status_code == 201
    return r.json()["note_id"]


def test_evidence_route_ranks_and_cites(client):
    wanted = _seed_note(
        client,
        "Jarvis shipped push-to-talk speech input and Piper voice output.",
        tags=["voice"],
    )
    _seed_note(client, "The Dell Latitude 3340 runs Ubuntu Server.", tags=["hardware"])
    r = client.get("/api/v1/memory/evidence", params={"q": "what did we ship for voice"})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["evidence"][0]["note_id"] == wanted   # provenance: the citation handle
    assert body["evidence"][0]["score"] > 0


def test_evidence_route_is_honest_when_no_source(client):
    _seed_note(client, "Unrelated gardening note about tomatoes.")
    r = client.get("/api/v1/memory/evidence", params={"q": "quantum flux capacitor"})
    assert r.status_code == 200
    assert r.json()["count"] == 0
    assert r.json()["evidence"] == []


def test_evidence_audit_stores_metadata_not_the_question(client):
    _seed_note(client, "Note about the home server.", tags=["server"])
    secret_question = "zzuniquequestiontextzz server"
    r = client.get("/api/v1/memory/evidence", params={"q": secret_question})
    assert r.status_code == 200
    events = client.app.state.db.recent_events(20)
    assert "memory.searched" in [e["event_type"] for e in events]
    # the question is user data: it must not be copied into the audit table
    assert "zzuniquequestiontextzz" not in json.dumps(events, default=str)
