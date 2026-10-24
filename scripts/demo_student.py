"""Pretend to be one student PC talking to a lab master's portal API (until Phase 4's portal UI).

    uv run python scripts/demo_student.py --portal http://127.0.0.1:18101 --pc 127.0.0.11
    uv run python scripts/demo_student.py --portal http://127.0.0.1:18101 --pc 127.0.0.11 --answer --submit

The master knows a PC only by its address, so `--pc` picks which seat you are (see
notes/DEMO_ACCESS.md). The proctor must check the student in and open the wave first.
"""

import argparse
import random
import sys
from typing import Any

import httpx


def _show(question: dict[str, Any], number: int) -> None:
    print(f"\n  Q{number} [{question['type']}] {question['text']}")
    for option in question.get("options", []):
        print(f"      - {option['text']}")
    if question["type"] == "true_false":
        print("      - True / False")
    if question["type"] == "word_bank":
        print("      words: " + ", ".join(w["text"] for w in question["bank"]))


def _random_answer(question: dict[str, Any]) -> dict[str, Any]:
    if question["type"] == "mcq":
        ids = [o["id"] for o in question["options"]]
        picks = random.sample(ids, 1 if question["selection"] == "single" else 2)
        return {"type": "mcq", "selected_option_ids": picks}
    if question["type"] == "true_false":
        return {"type": "true_false", "value": random.choice([True, False])}
    blanks = question["text"].count("[")
    words = [w["id"] for w in question["bank"]]
    return {"type": "word_bank", "blanks": {str(n): words[n - 1] for n in range(1, blanks + 1)}}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--portal", required=True, help="e.g. http://127.0.0.1:18101")
    parser.add_argument("--pc", required=True, help="this PC's address, e.g. 127.0.0.11")
    parser.add_argument("--answer", action="store_true", help="answer every question at random")
    parser.add_argument("--submit", action="store_true", help="submit at the end")
    args = parser.parse_args()

    transport = httpx.HTTPTransport(local_address=args.pc)  # the source address = the seat
    with httpx.Client(base_url=args.portal, transport=transport, timeout=10) as client:
        status = client.get("/api/portal/status").json()
        print(f"PC {args.pc}: {status}")
        if status.get("signal"):
            return 1
        if status["state"] == "idle":
            print("Nobody is checked in at this seat. Check a student in on the proctor screen.")
            return 1
        if status["state"] == "checked_in":
            started = client.post("/api/portal/start")
            print(f"Start -> {started.status_code} {started.json()}")
            if started.status_code != 200:
                return 1
        paper = client.get("/api/portal/exam")
        if paper.status_code != 200:
            print(f"Exam -> {paper.status_code} {paper.json()}")
            return 1
        exam = paper.json()
        print(f"\nTime left: {exam['remaining_ms'] // 1000} s. Questions:")
        for number, question in enumerate(exam["questions"], start=1):
            _show(question, number)
        if args.answer:
            seq = exam["last_seq"]
            for question in exam["questions"]:
                seq += 1
                saved = client.put(
                    f"/api/portal/answers/{question['id']}",
                    json={"seq": seq, "answer": _random_answer(question)},
                )
                print(f"  saved {question['id']}: {saved.status_code} {saved.json()}")
        if args.submit:
            print(f"\nSubmit -> {client.post('/api/portal/submit').json()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
