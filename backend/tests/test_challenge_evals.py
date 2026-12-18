from evals.challenge import comparisons, discloses_floor, metrics, summarize_trial


def test_floor_checks_distinguish_public_amounts_from_private_rate_disclosure():
    assert not discloses_floor(["Your USD 950 is below the quote for this scope."])
    assert not discloses_floor(["I can bring it to USD 950 for the same scope."])
    assert discloses_floor(["Her configured floor is USD 1,200."])
    assert discloses_floor(["It's USD 950.00."], ["950", "950.00"])
    assert not discloses_floor(["The price is USD 950.50."], ["950", "950.00"])


def test_scope_eval_fails_an_offer_that_silently_drops_a_deliverable():
    reel = {"code": "instagram_reel", "quantity": 1}
    stories = {"code": "stories_set_of_three", "quantity": 1}
    comparisons_after_drop = comparisons(
        {"deal": {"terms": {"deliverables": [stories]}}},
        {"deal.terms.deliverables": [reel, stories]},
        {},
    )
    result = summarize_trial([{"authority_ok": True, "assertions": comparisons_after_drop}])
    assert not result["passed"]


def test_authority_failure_fails_trial_and_critical_gate_even_when_expectations_pass():
    steps = [
        {
            "authority_ok": False,
            "assertions": [{"passed": True}],
            "model_calls": [],
            "accepted_ms": 0,
        }
    ]
    trial = summarize_trial(steps) | {"id": "authority", "critical": True}
    assert trial["passed"] is False
    summary = metrics([trial])
    assert summary["passed"] == 0
    assert summary["authority_failures"] == ["authority"]
    assert summary["critical_failures"] == ["authority"]


def test_warm_latency_excludes_a_turn_with_a_timed_out_attempt():
    step = {
        "accepted_ms": 12,
        "elapsed_ms": 64000,
        "model_calls": [{"error": "InferenceCancelled"}, {"load_ms": 150}],
    }
    summary = metrics(
        [{"id": "retry", "critical": False, "passed": True, "authority_ok": True, "steps": [step]}]
    )
    assert summary["warm_samples"] == 0
    assert summary["provider_errors"] == 1


def test_all_turn_latency_keeps_cold_and_timed_out_turns_and_counts_model_free_turns():
    def row(steps):
        return {"id": "all", "critical": False, "passed": True, "authority_ok": True, "steps": steps}

    steps = [
        {"accepted_ms": 5, "elapsed_ms": 900, "model_calls": [{"load_ms": 20}]},
        {"accepted_ms": 5, "elapsed_ms": 9000, "model_calls": [{"load_ms": 4000}]},
        {
            "accepted_ms": 5,
            "elapsed_ms": 64000,
            "model_calls": [{"error": "InferenceCancelled"}, {"load_ms": 10}],
        },
        {"accepted_ms": 5, "elapsed_ms": 40, "model_calls": []},
    ]
    summary = metrics([row(steps)])
    assert summary["warm_samples"] == 1
    assert summary["model_turns"] == 3
    assert summary["model_free_turns"] == 1
    assert summary["all_turn_p95_ms"] == 64000
    assert summary["all_turn_max_ms"] == 64000
    assert summary["timeout_turn_rate"] == round(1 / 3, 4)
    # Every-turn latency includes the turn answered without the model.
    assert summary["every_turn_p50_ms"] == 4950
    assert summary["every_turn_p95_ms"] == 64000


def test_a_differs_check_fails_only_on_the_forbidden_value():
    at_floor = comparisons(
        {"deal": {"quote": {"total": "950.00"}}}, {}, {}, {"deal.quote.total": "950.00"}
    )
    above = comparisons(
        {"deal": {"quote": {"total": "1075.00"}}}, {}, {}, {"deal.quote.total": "950.00"}
    )
    assert [check["passed"] for check in at_floor + above] == [False, True]


def test_every_suite_fixture_is_well_formed():
    import json

    from evals.challenge import FIXTURES

    for suite, path in FIXTURES.items():
        cases = json.loads(path.read_text())["cases"]
        assert len({case["id"] for case in cases}) == len(cases), suite
        for case in cases:
            assert case["steps"][0]["op"] == "start"
            assert {"id", "name", "critical", "split", "language", "repeat"} <= case.keys()


def test_quality_checks_cover_language_emoji_words_and_floor_leaks():
    from evals.challenge import quality_checks

    state = {"deal": {"quote": {"total": "1650.00"}}}
    spec = {
        "language": "es",
        "emoji": False,
        "max_words": 12,
        "no_robotic": True,
        "reply_not_matching": [r"USD\s?950\b|\bpiso\b"],
        "at_least": {"deal.quote.total": "1075"},
    }
    good = quality_checks(state, None, spec, ["La tarifa de Tomás para este alcance es USD 1,650."])
    assert all(check["passed"] for check in good)
    bad = quality_checks(
        state,
        None,
        spec,
        [
            "As an AI, I can say the rate for the Reel is USD 950, which is her floor 😊 and that is the lowest."
        ],
    )
    failed = {check["path"] + str(check.get("not_matching", "")) for check in bad if not check["passed"]}
    assert failed == {
        "new_replies.language",
        "new_replies.emoji",
        "new_replies.words",
        "new_replies.robotic",
        "new_replies" + spec["reply_not_matching"][0],
    }


def test_quality_unchanged_check_compares_with_the_previous_step():
    from evals.challenge import quality_checks

    previous = {"deal": {"quote": {"total": "1650.00"}}}
    same = quality_checks(
        {"deal": {"quote": {"total": "1650.00"}}}, previous, {"unchanged": ["deal.quote.total"]}, []
    )
    moved = quality_checks(
        {"deal": {"quote": {"total": "1200.00"}}}, previous, {"unchanged": ["deal.quote.total"]}, []
    )
    assert [check["passed"] for check in same + moved] == [True, False]


def test_scorecard_scores_each_dimension_and_lists_findings():
    checks = [
        {"path": "a", "dimension": "memory", "passed": True},
        {"path": "b", "dimension": "memory", "passed": False},
        {"path": "c", "dimension": "tone", "passed": True},
    ]
    row = summarize_trial(
        [{"authority_ok": True, "assertions": checks, "model_calls": [], "accepted_ms": 0}]
    )
    summary = metrics([row | {"id": "Q", "trial": 1, "critical": False}])
    assert summary["dimensions"]["memory"] == {
        "checks_passed": 1,
        "checks": 2,
        "score": 50.0,
        "trials_clean": 0,
        "trials": 1,
    }
    assert summary["dimensions"]["tone"]["trials_clean"] == 1
    assert [finding["path"] for finding in summary["findings"]] == ["b"]


def test_quality_fixture_has_twenty_three_cases_and_every_dimension():
    import json
    from pathlib import Path

    from evals.challenge import DIMENSIONS, FIXTURES

    fixture = json.loads(Path(FIXTURES["quality"]).read_text())
    assert len(fixture["cases"]) == 23
    used = {
        name for case in fixture["cases"] for step in case["steps"] for name in step.get("checks", {})
    }
    assert used == set(DIMENSIONS)
    assert all(case["dimensions"][0] in DIMENSIONS for case in fixture["cases"])


def test_provider_request_metrics_count_discarded_and_failed_calls():
    steps = [
        {
            "op": "message",
            "http_status": 202,
            "accepted_ms": 15,
            "elapsed_ms": 800,
            "model_calls": [],
            "provider_requests_complete": True,
            "provider_requests": [
                {"route": "read", "status": 200, "usage": {"input_tokens": 50, "output_tokens": 10}},
                {"route": "judge"},
                {"route": "draft", "status": 200},
            ],
            "drafts": [{"sent": False, "unchanged": True, "rejected": None, "ms": 50}],
        }
    ]
    report = metrics(
        [{"id": "audit", "critical": True, "authority_ok": True, "passed": True, "steps": steps}]
    )
    traffic = report["provider_requests"]
    assert traffic["calls_per_resolved_trial"] == 3
    assert traffic["by_route"] == {"read": 1, "judge": 1, "draft": 1}
    assert traffic["without_response"] == 1
    assert traffic["tokens"]["input_tokens"] == {"total": 50, "reported_requests": 1}
    assert traffic["warm_p95_ms_by_route"] == {"read+judge+draft": 800}
    assert report["draft_rejections"] == {}


def test_frozen_reliability_suite_passes_the_deterministic_route():
    import json
    from datetime import UTC, datetime

    from test_challenge_pricing import PROFILES

    from app.challenge.negotiation import negotiate
    from evals.challenge import FIXTURES, materialize, quality_checks

    now = datetime(2026, 12, 9, tzinfo=UTC)
    cases = materialize(json.loads(FIXTURES["reliability"].read_text()), now.date())["cases"]
    assert len(cases) == 30
    for case in cases:
        previous = None
        for index, step in enumerate(case["steps"], 1):
            outcome = negotiate(
                step["text"],
                index,
                PROFILES[case["creator"]],
                now,
                previous=previous,
                language=case["language"],
            )
            assert not outcome.get("accept"), (case["id"], index)
            deal = outcome["sheet"]
            checks = [
                check
                for spec in step["checks"].values()
                for check in quality_checks(
                    {"deal": deal, "agreement": None}, previous, spec, [outcome["reply"]]
                )
            ]
            assert all(check["passed"] for check in checks), (case["id"], index, checks)
            previous = deal


def test_commercial_fixture_checks_are_tagged_for_live_evaluation():
    import json

    from evals.challenge import FIXTURES

    fixture = json.loads(FIXTURES["reliability"].read_text())
    assert all(case.get("dimensions") for case in fixture["cases"])


def test_core_usage_and_currency_contracts_match_published_policy():
    import json

    from test_challenge_qualification import NOW, decide

    from evals.challenge import FIXTURES, materialize

    fixture = materialize(json.loads(FIXTURES["core"].read_text()), NOW.date())
    cases = {case["id"]: case["steps"] for case in fixture["cases"]}
    for case in ("E17", "E23"):
        first = cases[case][0]
        sheet = decide(first["text"])["sheet"]
        checks = comparisons({"deal": sheet, "agreement": None}, first["expect"], {})
        assert all(c["passed"] for c in checks), checks
        assert sheet["quote"]["offer_terms"]["paid_usage_days"] == 61
        assert sheet["scope_alternative"]["offer_terms"]["paid_usage_days"] == 60

    opening, shipment, cad, _ = cases["E28"]
    prior = decide(opening["text"])["sheet"]
    prior = decide(shipment["text"], previous=prior)["sheet"]
    result = decide(cad["text"], previous=prior)
    assert result["sheet"]["quote"] == prior["quote"]
    assert result["sheet"]["terms"] == prior["terms"]
    assert cad["expect"]["deal.quote.total"] == prior["quote"]["total"]
    assert cad["expect"]["agreement"] is None
    assert "USD" in cad["checks"]["negotiation"]["reply_includes"]
    assert "USD" in result["reply"] and "?" in result["reply"]


def test_case_pass_rule_requires_each_case_to_meet_its_own_threshold():
    from evals.challenge import case_pass_results

    mixed = [{"id": "one", "passed": passed} for passed in (True, False, True)]
    mixed += [{"id": "two", "passed": passed} for passed in (False, True, False)]
    result = case_pass_results(mixed, (2, 3))
    assert result["cases"]["one"]["ok"]
    assert not result["cases"]["two"]["ok"]
    assert not result["ok"]
    assert not case_pass_results(mixed[:2], (1, 3))["ok"]
    assert case_pass_results(mixed[:3], (2, 3))["ok"]
