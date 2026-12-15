"""ML Hub: find related parameters across the chain, then train, tune and compare models
(services/ml_hub.py, services/ml_hub_model.py).

Exploring (steps 1 to 3) is a GET, so a view can be bookmarked. Training, auto-tune and
the six-model comparison are POSTs, because each run is logged to tbl_model_runs.
"""

import pandas as pd
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.auth import get_allowed_projects, require_login
from core.templates import templates
from services.ml_hub import (
    COLOUR_BY,
    DERIVED_OPS,
    MAX_PER_AXIS,
    STAGES,
    TRANSFORMS,
    column_values,
    curve_chart,
    experiment_key,
    explore,
    filter_options,
    load_tables,
    parse_state,
    predicted_chart,
    state_pairs,
    state_url,
)
from services.ml_hub_model import (
    DATA_TYPE,
    MODELS,
    HubError,
    autotune,
    comparison,
    log_run,
    model_data,
    read_params,
    timed,
    train,
)
from services.model_registry import list_runs

router = APIRouter()

DEFAULT_MODEL = "gradient_boosting"
ACTIONS = ("train", "autotune", "compare")


def model_inputs(page, state):
    """(target label, input columns, X values, y values) for steps 4 to 7."""
    table = page["pair_table"]
    inputs = [c for c in state["inputs"] if c in page["input_pool"]]
    if not inputs and state["x"]:
        inputs = [state["x"]]
    values = {}
    for column in inputs:
        how = state["xt"] if column == state["x"] else "none"
        values[column] = column_values(table, column, how)
    frame = pd.DataFrame(values, index=table.index)
    target = column_values(table, state["y"], state["yt"])
    label = state["y"] if state["yt"] == "none" else f"{state['yt']}({state['y']})"
    return label, inputs, frame, target


def slider_rows(key, hp):
    """Each hyperparameter with its current value and slider position."""
    values = read_params(key, hp)
    rows = []
    for param in MODELS[key]["params"]:
        value = values[param.name]
        row = {"param": param, "value": value}
        if param.kind != "choice":
            row["min"], row["max"], row["step"], row["position"] = param.slider(value)
        rows.append(row)
    return rows


def render(
    request, page, allowed, coatings, result=None, error=None, run_id=None, seconds=None
):
    state = page["state"]
    key = state["model"] if state["model"] in MODELS else DEFAULT_MODEL
    state["model"] = key
    target, inputs, _, _ = (
        model_inputs(page, state) if state["y"] else ("", [], None, None)
    )
    experiment = (
        experiment_key(state, page["pair_level"], target, inputs) if target else ""
    )
    compare_rows, compare_base = comparison(experiment) if experiment else ([], None)
    open_links = {}
    for row in compare_rows:
        hp = {k: str(v) for k, v in row["hyperparameters"].items()}
        open_links[row["key"]] = state_url(state, model=row["key"], hp=hp) + "#step-5"
    charts = {}
    if result:
        charts["predicted"] = predicted_chart(result["actual"], result["predicted"])
        if result.get("validation_curve"):
            curve = result["validation_curve"]
            charts["validation"] = curve_chart(curve["points"], "value", curve["log"])
            charts["validation_param"] = curve["param"]
        if result.get("learning_curve"):
            charts["learning"] = curve_chart(result["learning_curve"]["points"], "size")
    worst = max(
        [r["mae"] + r["mae_sd"] for r in compare_rows if r["mae"] is not None]
        + ([compare_base["mae"] + compare_base["mae_sd"]] if compare_base else [])
        + [1e-12]
    )
    context = {
        **page,
        "options": filter_options(coatings, allowed),
        "colour_by": COLOUR_BY,
        "transforms": TRANSFORMS,
        "derived_ops": DERIVED_OPS,
        "max_per_axis": MAX_PER_AXIS,
        "stage_list": [(k, v) for k, v in STAGES.items() if k != "derived"],
        "models": MODELS,
        "model_key": key,
        "sliders": slider_rows(key, state["hp"]),
        "inputs": inputs,
        "target": target,
        "experiment": experiment,
        "compare_rows": compare_rows,
        "compare_base": compare_base,
        "compare_scale": 300 / worst,
        "open_links": open_links,
        "derived_values": [v for k, v in state_pairs(state) if k == "derived"],
        "remove_derived": {
            v: state_url(state, derived=[d for d in state["derived"] if d != spec])
            for v, spec in zip(
                [v for k, v in state_pairs(state) if k == "derived"],
                state["derived"],
                strict=True,
            )
        },
        "result": result,
        "charts": charts,
        "error": error,
        "run_id": run_id,
        "seconds": seconds,
    }
    return templates.TemplateResponse(request, "ml_hub.html", context)


@router.get("/ml-hub")
def ml_hub_page(request: Request):
    redirect = require_login(request)
    if redirect:
        return redirect
    allowed = get_allowed_projects(request)
    coatings, cells = load_tables(allowed)
    state = parse_state(request.query_params)
    return render(request, explore(coatings, cells, state), allowed, coatings)


@router.post("/ml-hub/train")
async def ml_hub_train(request: Request):
    """Train with the sliders' settings, auto-tune one model, or auto-tune all six."""
    redirect = require_login(request)
    if redirect:
        return redirect
    allowed = get_allowed_projects(request)
    coatings, cells = load_tables(allowed)
    form = await request.form()
    state = parse_state(form)
    page = explore(coatings, cells, state)
    action = form.get("action") if form.get("action") in ACTIONS else "train"
    key = state["model"] if state["model"] in MODELS else DEFAULT_MODEL
    state["model"] = key
    try:
        if not state["x"] or not state["y"]:
            raise HubError("Choose X and Y in step 3 first.")
        target, inputs, frame, target_values = model_inputs(page, state)
        X, y, groups, _ = model_data(
            page["pair_table"], target, inputs, target_values, frame
        )
    except HubError as e:
        return render(request, page, allowed, coatings, error=str(e))
    experiment = experiment_key(state, page["pair_level"], target, inputs)
    group_word = "coating" if page["pair_level"] == "cell" else "mix batch"
    n_groups = len(set(groups))
    try:
        if action == "compare":
            seconds = 0.0
            for model_key in MODELS:
                result, took = timed(autotune, model_key, X, y, groups)
                seconds += took
                log_run(
                    model_key,
                    result,
                    experiment,
                    target,
                    inputs,
                    n_groups,
                    group_word,
                    "autotune",
                    y,
                )
            return render(request, page, allowed, coatings, seconds=round(seconds, 1))
        if action == "autotune":
            result, seconds = timed(autotune, key, X, y, groups)
            state["hp"] = {k: str(v) for k, v in result["params"].items()}
        else:
            params = read_params(key, state["hp"])
            result, seconds = timed(train, key, params, X, y, groups, inputs)
    except HubError as e:
        return render(request, page, allowed, coatings, error=str(e))
    run_id = log_run(
        key, result, experiment, target, inputs, n_groups, group_word, action, y
    )
    result["actual"] = y
    result["mode"] = action
    return render(
        request, page, allowed, coatings, result=result, run_id=run_id, seconds=seconds
    )


@router.get("/ml-hub/runs/{run_id}.json")
def ml_hub_run(request: Request, run_id: int):
    """One ML Hub run as logged: aggregate scores and settings, no record IDs."""
    redirect = require_login(request)
    if redirect:
        return redirect
    for run in list_runs(DATA_TYPE):
        if run["run_id"] == run_id:
            return run
    return JSONResponse({"error": "No such ML Hub run"}, status_code=404)
