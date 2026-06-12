from soccer.catigoal.plan import Action, Plan, PlannedMatch, PlannedStage


def test_action_values():
    assert Action.CREATE.value == "create"
    assert Action.UPDATE.value == "update"
    assert Action.SKIP.value == "skip"


def test_plan_summary_counts_by_type_and_action():
    plan = Plan()
    plan.stages.append(
        PlannedStage(
            action=Action.CREATE,
            league_abbrev="OPEN",
            name="Swiss",
            stage_type="swiss",
            order=1,
            swiss_rounds=7,
            stage_round_indexes=[1, 2, 3],
        )
    )
    plan.matches.append(
        PlannedMatch(
            action=Action.CREATE,
            league_abbrev="OPEN",
            stage_key=("OPEN", "Swiss"),
            sequence=1,
            home_team_cid=1,
            away_team_cid=2,
            is_bye=False,
            status="scheduled",
            last_published="t",
        )
    )
    plan.matches.append(
        PlannedMatch(
            action=Action.SKIP,
            league_abbrev="OPEN",
            stage_key=("OPEN", "Swiss"),
            sequence=1,
            home_team_cid=1,
            away_team_cid=2,
            is_bye=False,
            status="scheduled",
            last_published="t",
        )
    )
    s = plan.summary()
    assert s["stages"]["create"] == 1
    assert s["matches"]["create"] == 1
    assert s["matches"]["skip"] == 1
