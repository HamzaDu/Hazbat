"""The ML Hub (services/ml_hub.py, services/ml_hub_model.py, routers/ml_hub.py). Most
tests use a small synthetic cohort and need no database; the page tests need the dev
seed and remove the runs they log.

pytest -q tests/test_ml_hub.py
"""

import math

import numpy as np
import pandas as pd
import pytest
from starlette.datastructures import QueryParams

import routers.ml_hub as hub_router
from core.db import get_admin_connection
from services import ml_hub_model as models
from services.ml_hub import (
    MAX_PER_AXIS,
    PARAMETERS,
    STAGES,
    add_derived,
    build_cohort,
    chosen,
    cycle_outcomes,
    explore,
    level_for,
    pair_r,
    parse_state,
    state_url,
)
from tests.test_process import client, needs_database  # noqa: F401


def synthetic(n_coatings=12, cells_per=3, seed=0):
    """Coatings whose solids content drives coat weight, a ΔQ feature and cycle life."""
    rng = np.random.default_rng(seed)
    coating_columns = [
        c for c, (s, _) in PARAMETERS.items() if STAGES[s][1] == "coating"
    ]
    cell_columns = [c for c, (s, _) in PARAMETERS.items() if STAGES[s][1] == "cell"]
    coatings, cells = [], []
    for i in range(n_coatings):
        solids = rng.uniform(0.55, 0.7)
        row = dict.fromkeys(coating_columns, np.nan)
        row.update(
            {
                "coating_id": f"COAT-{i:02d}",
                "project": "LEAP" if i % 4 else "FAST",
                "chemistry": "NMC811",
                "mixing_id": f"MIX-{i // 2:02d}",
                "material_id": "MAT-1",
                "made_by": "AL",
                "month": "2026-11",
                "supplier": "A",
                "active_pct": solids * 130,
                "mix_energy_kj": rng.uniform(100, 300),
                "coat_weight_gsm": 80 + solids * 60 + rng.normal(0, 2),
            }
        )
        row["knead_energy_kj"] = row["mix_energy_kj"] * 0.4
        coatings.append(row)
        for j in range(cells_per):
            cell = dict.fromkeys(cell_columns, np.nan)
            cell.update(
                {
                    "record_id": f"COAT-{i:02d}-CC-{j}",
                    "coating_id": row["coating_id"],
                    "cell_project": row["project"],
                    "cell_type": "Coin cell",
                    "protocol": "long_term",
                    "source": "braid",
                    "log_var_dq": -4 + solids * 2 + rng.normal(0, 0.1),
                    "cycle_life": 10 ** (3.5 - solids * 1.5 + rng.normal(0, 0.05)),
                }
            )
            cells.append(cell)
    return pd.DataFrame(coatings), pd.DataFrame(cells)


def state(query=""):
    return parse_state(QueryParams(query))


# --- Data and correlation ------------------------------------------------------------


def test_pairs_need_five_rows_and_varying_values():
    x = pd.Series([1, 2, 3, 4, np.nan, 6])
    r, n = pair_r(x, pd.Series([2, 4, 6, 8, 10, np.nan]), "pearson")
    assert r is None and n == 4
    r, n = pair_r(pd.Series([1, 2, 3, 4, 5]), pd.Series([1, 4, 9, 16, 25]), "spearman")
    assert r == pytest.approx(1.0) and n == 5
    r, _ = pair_r(pd.Series([1, 2, 3, 4, 5]), pd.Series([3, 3, 3, 3, 3]), "pearson")
    assert r is None


def test_cells_only_when_a_cell_parameter_is_chosen():
    s = state("rows=cells")
    assert level_for(s, ["mix_energy_kj", "porosity_pct"]) == "coating"
    assert level_for(s, ["mix_energy_kj", "cycle_life"]) == "cell"
    assert level_for(state("rows=coatings"), ["cycle_life"]) == "coating"


def test_a_coating_row_carries_the_mean_of_its_cells():
    coatings, cells = synthetic()
    table = build_cohort(coatings, cells, state(), "coating")
    first = cells[cells["coating_id"] == "COAT-00"]["cycle_life"].mean()
    assert len(table) == 12
    assert table.loc[table["coating_id"] == "COAT-00", "cycle_life"].iloc[
        0
    ] == pytest.approx(first)
    cell_table = build_cohort(coatings, cells, state(), "cell")
    assert len(cell_table) == 36
    assert set(cell_table["group_id"]) == set(coatings["coating_id"])


def test_filters_narrow_the_cohort():
    coatings, cells = synthetic()
    table = build_cohort(coatings, cells, state("project=FAST"), "cell")
    assert set(table["coating_id"]) == {"COAT-00", "COAT-04", "COAT-08"}
    assert len(build_cohort(coatings, cells, state("cell_type=SLP"), "coating")) == 0


def test_derived_features_join_the_table():
    coatings, cells = synthetic()
    s = state("derived=coat_weight_gsm|ratio|active_pct&derived=mix_energy_kj|log10")
    table = add_derived(build_cohort(coatings, cells, s, "coating"), s)
    expected = coatings["coat_weight_gsm"] / coatings["active_pct"]
    assert np.allclose(table["coat_weight_gsm/active_pct"], expected)
    assert np.allclose(
        table["log10(mix_energy_kj)"], np.log10(coatings["mix_energy_kj"])
    )


def test_request_values_outside_the_lists_are_ignored():
    s = state("x=porosity;DROP&y=cycle_life&xt=exp&rows=all&rp=nope&derived=a|ratio|b")
    assert s["x"] == "" and s["y"] == "cycle_life"
    assert s["xt"] == "none" and s["rows"] == "cells"
    assert s["row_params"] == [] and s["derived"] == []


def test_each_axis_is_capped():
    picks, over = chosen(list(PARAMETERS), list(PARAMETERS))
    assert len(picks) == MAX_PER_AXIS and over


def test_explore_builds_the_matrix_scatter_and_duplicates():
    coatings, cells = synthetic()
    s = state(
        "mode=across&row_stages=mixing&col_stages=coating&col_stages=cycling"
        "&x=active_pct&y=cycle_life&cell=COAT-03-CC-1"
    )
    page = explore(coatings, cells, s)
    assert page["level"] == "cell"
    assert "cycle_life" in page["cols"] and "active_pct" in page["rows"]
    assert all(len(line) == len(page["cols"]) for line in page["grid"])
    assert page["scatter"]["r"] < -0.5
    assert sum(p["highlight"] for p in page["scatter"]["points"]) == 1
    assert page["duplicates"].get("knead_energy_kj") == "mix_energy_kj"
    within = explore(coatings, cells, state("mode=within&stages=mixing"))
    assert within["links"][0]["duplicate"]


def test_sparse_parameters_are_hidden():
    coatings, cells = synthetic()
    coatings.loc[coatings.index[2:], "binder_pct"] = np.nan
    coatings.loc[coatings.index[:2], "binder_pct"] = 3.0
    page = explore(coatings, cells, state("mode=within&stages=mixing"))
    assert "binder_pct" not in page["rows"]
    assert "binder_pct" in [c for c, _ in page["hidden"]]


def test_links_keep_the_settings():
    s = state("project=LEAP&rp=active_pct&derived=active_pct|sqrt")
    url = state_url(s, x="active_pct", y="cycle_life")
    assert (
        "project=LEAP" in url
        and "x=active_pct" in url
        and "derived=active_pct%7Csqrt" in url
    )


def test_cycle_outcomes():
    summary = [(n, 100.0 - n * 0.5, 0.999) for n in range(1, 120)]
    result = cycle_outcomes(summary)
    assert result["cycle_life"] == 41.0  # first cycle below 80% of 99.5
    assert result["first_discharge_mah"] == 99.5
    assert result["retention_100_pct"] == pytest.approx(100 * 50 / 99.5, abs=0.01)
    assert cycle_outcomes([])["cycle_life"] is None


# --- Models
# ----------------------------------------------------------------------------


def model_rows(n_coatings=12):
    coatings, cells = synthetic(n_coatings)
    s = state("x=active_pct&y=cycle_life&yt=log10&inputs=active_pct&inputs=log_var_dq")
    page = explore(coatings, cells, s)
    target, inputs, frame, values = hub_router.model_inputs(page, s)
    X, y, groups, _ = models.model_data(
        page["pair_table"], target, inputs, values, frame
    )
    return X, y, groups, inputs


def test_parameters_are_clamped_and_defaulted():
    alpha = models.MODELS["elastic_net"]["params"][0]
    assert alpha.parse("1000") == 10.0
    assert alpha.parse("nan") == alpha.default
    assert alpha.parse("abc") == alpha.default
    assert alpha.slider(0.1)[3] == -1.0
    kernel = models.MODELS["gaussian_process"]["params"][0]
    assert kernel.parse("evil") == "rbf"


def test_search_stays_within_the_budget():
    for key, spec in models.MODELS.items():
        candidates = models.random_candidates(key, 40)
        assert 1 < len(candidates) <= spec["budget"]
        assert candidates[0] == {p.name: p.default for p in spec["params"]}


@pytest.mark.parametrize("key", list(models.MODELS))
def test_every_model_fits(key):
    X, y, groups, _ = model_rows()
    model = models.make_estimator(key, models.read_params(key, {}), X.shape[1], len(y))
    model.fit(X, y)
    assert model.predict(X).shape == y.shape


def test_training_scores_on_groups_it_never_saw():
    X, y, groups, inputs = model_rows()
    result = models.train(
        "elastic_net", models.read_params("elastic_net", {}), X, y, groups, inputs
    )
    assert result["folds"] == 5 and len(result["fold_mae"]) == 5
    assert result["mae"] < result["baseline_mae"]
    assert {i["feature"] for i in result["importance"]} == set(inputs)
    assert result["validation_curve"]["param"] == "alpha"
    assert len(result["learning_curve"]["points"]) == 4


def test_autotune_is_nested_and_fills_the_sliders():
    X, y, groups, _ = model_rows()
    result = models.autotune("knn", X, y, groups)
    assert 1 <= result["params"]["n_neighbors"] <= 30
    assert result["r2"] is not None and result["inner_r2"] is not None
    assert not math.isnan(result["mae"])


def test_too_few_rows_or_groups_is_explained():
    X, y, groups, inputs = model_rows()
    table = pd.DataFrame({"group_id": ["a"] * 9 + ["b"] * 9, "row_id": range(18)})
    values = pd.DataFrame({"f": range(18)}, dtype=float)
    with pytest.raises(models.HubError, match="groups"):
        models.model_data(table, "t", ["f"], pd.Series(range(18), dtype=float), values)
    with pytest.raises(models.HubError, match="at least"):
        models.model_data(
            table.head(5), "t", ["f"], pd.Series(range(5), dtype=float), values.head(5)
        )


# --- Pages
# -----------------------------------------------------------------------------


@pytest.fixture
def synthetic_tables(monkeypatch):
    data = synthetic()
    monkeypatch.setattr(
        hub_router, "load_tables", lambda allowed: (data[0].copy(), data[1].copy())
    )
    yield
    conn = get_admin_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM tbl_model_runs WHERE data_type = %s", (models.DATA_TYPE,))
    conn.commit()
    cur.close()
    conn.close()


@needs_database
def test_page_needs_login_and_loads_with_the_seed(client):  # noqa: F811
    from fastapi.testclient import TestClient

    import main

    assert (
        TestClient(main.app, follow_redirects=False).get("/ml-hub").status_code == 303
    )
    response = client.get("/ml-hub")
    assert response.status_code == 200
    assert (
        "Find related features" in response.text and "Compare models" in response.text
    )


@needs_database
def test_training_logs_a_run_and_compares(client, synthetic_tables):  # noqa: F811
    form = {
        "x": "active_pct",
        "y": "cycle_life",
        "yt": "log10",
        "model": "elastic_net",
        "inputs": ["active_pct", "log_var_dq"],
        "action": "train",
    }
    response = client.post("/ml-hub/train", data=form)
    assert response.status_code == 200
    assert "Logged to tbl_model_runs as run #" in response.text
    run_id = int(response.text.split("run #")[1].split("<")[0])
    run = client.get(f"/ml-hub/runs/{run_id}.json").json()
    assert run["model"] == "Elastic Net" and run["params"]["mode"] == "train"
    page = client.get(
        "/ml-hub?x=active_pct&y=cycle_life&yt=log10&inputs=active_pct&inputs=log_var_dq"
    )
    assert "★ Elastic Net" in page.text and "Baseline (mean)" in page.text
    assert client.get("/ml-hub/runs/999999.json").status_code == 404


# --- Configuration and predictions ----------------------------------------------------


def test_a_configuration_round_trips():
    from services.ml_hub import load_config, state_config

    s = state(
        "rows=coatings&project=LEAP&mode=within&stages=mixing&rp=active_pct"
        "&derived=active_pct|sqrt&x=active_pct&y=cycle_life&yt=log10&model=svr"
        "&hp_C=3.5&inputs=active_pct&inputs=log_var_dq"
    )
    loaded = load_config(state_config(s))
    for key in (
        "rows",
        "project",
        "mode",
        "stages",
        "row_params",
        "derived",
        "x",
        "y",
        "yt",
        "model",
        "inputs",
    ):
        assert loaded[key] == s[key]
    assert loaded["hp"] == {"C": "3.5"}


def test_a_run_download_loads_and_junk_is_refused():
    from services.ml_hub import ConfigError, load_config, state_config

    run = {"run_id": 1, "params": {"config": state_config(state("x=active_pct"))}}
    assert load_config(run)["x"] == "active_pct"
    with pytest.raises(ConfigError):
        load_config({"x": "active_pct"})
    with pytest.raises(ConfigError):
        load_config([1, 2])
    bad = state_config(state())
    bad["x"] = "porosity; DROP TABLE"
    assert load_config(bad)["x"] == ""


def test_predictions_back_transform_and_typed_values():
    from services.ml_hub import back_transform, manual_value

    assert back_transform(2.0, "log10") == pytest.approx(100.0)
    assert back_transform(3.0, "sqrt") == pytest.approx(9.0)
    assert back_transform(1.0, "rank") is None
    assert manual_value("100", "log10") == pytest.approx(2.0)
    assert manual_value("-1", "log10") is None
    assert manual_value("abc", "none") is None
    assert manual_value("5", "standardise") is None


def test_predict_refits_and_gives_a_range():
    X, y, groups, _ = model_rows()
    result = models.predict(
        "gaussian_process",
        models.read_params("gaussian_process", {}),
        X,
        y,
        groups,
        X[:3],
    )
    assert len(result["predicted"]) == 3 and len(result["std"]) == 3
    assert result["mae"] > 0 and result["n_train"] == len(y)
    assert np.allclose(result["predicted"], y[:3], atol=0.2)


@needs_database
def test_step_8_predicts_missing_rows_and_typed_values(
    client,  # noqa: F811
    synthetic_tables,
    monkeypatch,
):
    data = synthetic()
    cells = data[1].copy()
    cells.loc[cells.index[:3], "cycle_life"] = np.nan  # still cycling
    monkeypatch.setattr(hub_router, "load_tables", lambda allowed: (data[0], cells))
    form = {
        "x": "active_pct",
        "y": "cycle_life",
        "yt": "log10",
        "model": "elastic_net",
        "inputs": ["active_pct", "log_var_dq"],
        "pv_active_pct": "80",
        "pv_log_var_dq": "-2.8",
        "action": "predict",
    }
    response = client.post("/ml-hub/train", data=form)
    assert response.status_code == 200
    assert "COAT-00-CC-0" in response.text
    assert "for your values" in response.text
    assert "run #" not in response.text  # predictions are not logged


@needs_database
def test_configuration_export_and_load(client):  # noqa: F811
    exported = client.get("/ml-hub/config.json?x=active_pct&y=cycle_life&model=knn")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    body = exported.content
    loaded = client.post(
        "/ml-hub/config", files={"config_file": ("c.json", body, "application/json")}
    )
    assert loaded.status_code == 303
    assert "x=active_pct" in loaded.headers["location"]
    assert "model=knn" in loaded.headers["location"]
    refused = client.post(
        "/ml-hub/config", files={"config_file": ("c.json", b"not json", "text/plain")}
    )
    assert refused.status_code == 200 and "not valid JSON" in refused.text
