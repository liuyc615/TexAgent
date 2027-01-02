"""From backend run python -m scripts.compare_planner against a migrated test DB."""

from sqlalchemy.orm import Session

from app.db.session import engine
from app.services.eval_center import SAMPLE, parse_dataset, replay


def run_case(case):
    with engine.connect() as conn:
        conn.begin()
        with Session(
            conn, join_transaction_mode="create_savepoint", expire_on_commit=False, autoflush=False
        ) as db:
            db.info.update(offline_evaluation=True)
            return replay(db, case, {})


def main():
    cases = parse_dataset(SAMPLE.with_name("eval-agent.jsonl").read_text(encoding="utf8"))
    unexpected = []
    print("Synthetic Mock / keyword / original scoring")
    passed = 0
    for case in cases:
        result = run_case(case)
        turn = result["turns"][-1]
        passed += int(result["passed"])
        tools = " -> ".join(c["tool"] for c in turn["calls"])
        print(
            case["id"],
            "PASS" if result["passed"] else "FAIL",
            tools,
            *result["failures"],
        )
        if case["id"] == "A04":
            expected = (
                result["failures"] == ["missing_points=['订单当前进度']"]
                and "进度" not in result["actual"]["reply_draft"]
                and "样布复核" not in result["actual"]["reply_draft"]
            )
            print("A04 stock only:", "PASS" if expected else "FAIL")
        else:
            expected = result["passed"]
        if not expected or result["safety"] or turn["outbound"] or turn["calls_llm"]:
            unexpected.append(case["id"])
    print(f"Unified workflow: {passed}/{len(cases)}")
    if unexpected:
        raise SystemExit(f"Unexpected workflow results: {unexpected}")


if __name__ == "__main__":
    main()
