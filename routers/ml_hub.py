"""ML Hub: find related parameters across the chain, then train, tune and compare models
(services/ml_hub.py, services/ml_hub_model.py).

Exploring (steps 1 to 3) is a GET, so a view can be bookmarked or exported as a
configuration file and loaded again. Training, auto-tune, the six-model comparison and
predictions (step 8) are POSTs; every run except a prediction is logged to
tbl_model_runs.
"""

import json
from urllib.parse import urlencode

import numpy as np
import pandas as pd
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from core.auth import get_allowed_projects, require_login
from core.templates import templates
from services.ml_hub import (
    COLOUR_BY,
    DERIVED_OPS,
    MAX_PER_AXIS,
    STAGES,
    TRANSFORMS,
    ConfigError,
    back_transform,
    column_values,
    curve_chart,
    experiment_key,
    explore,
    filter_options,
    load_config,
    load_tables,
    manual_value,
    parse_state,
    predicted_chart,
    state_config,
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
    predict,
    read_params,
    timed,
    train,
)
from services.model_registry import list_runs

router = APIRouter()

DEFAULT_MODEL = "gradient_boosting"
ACTIONS = ("train", "autotune", "compare", "predict")
MAX_PREDICTED_ROWS = 200
MAX_CONFIG_BYTES = 100_000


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


def tuned_hp(result):
    """Auto-tune's best setting as form values."""
    return {k: str(v) for k, v in result["params"].items()}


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
    request,
    page,
    allowed,
    coatings,
    result=None,
    error=None,
    run_id=None,
    seconds=None,
    prediction=None,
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
        "prediction": prediction,
        "manual": prediction["manual_values"] if prediction else {},
        "config_url": "/ml-hub/config.json?" + urlencode(state_pairs(state)),
        "manual_ok": state["xt"] not in ("standardise", "rank"),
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
                    config=state_config(
                        {**state, "model": model_key, "hp": tuned_hp(result)}
                    ),
                )
            return render(request, page, allowed, coatings, seconds=round(seconds, 1))
        if action == "predict":
            prediction = make_prediction(page, state, key, X, y, groups, inputs, form)
            return render(request, page, allowed, coatings, prediction=prediction)
        if action == "autotune":
            result, seconds = timed(autotune, key, X, y, groups)
            state["hp"] = tuned_hp(result)
        else:
            params = read_params(key, state["hp"])
            result, seconds = timed(train, key, params, X, y, groups, inputs)
    except HubError as e:
        return render(request, page, allowed, coatings, error=str(e))
    run_id = log_run(
        key,
        result,
        experiment,
        target,
        inputs,
        n_groups,
        group_word,
        action,
        y,
        config=state_config(state),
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


def make_prediction(page, state, key, X, y, groups, inputs, form):
    """Refit the sliders' setting on every row; predict the cohort's rows that have
    every input but no Y, and the values typed into step 8."""
    table = page["pair_table"]
    _, _, frame, target_values = model_inputs(page, state)
    missing = frame.notna().all(axis=1) & target_values.isna()
    new_rows = frame[missing].head(MAX_PREDICTED_ROWS)
    row_ids = table.loc[new_rows.index, "row_id"].astype(str).tolist()

    typed = {c: (form.get("pv_" + c) or "").strip() for c in inputs}
    manual_error = None
    manual_row = None
    if any(typed.values()):
        values = []
        for column in inputs:
            how = state["xt"] if column == state["x"] else "none"
            values.append(manual_value(typed[column], how))
        if None in values:
            manual_error = "Give a number for every input (log10 and sqrt need > 0)."
        else:
            manual_row = values

    X_new = new_rows.to_numpy(dtype=float).reshape(-1, len(inputs))
    if manual_row:
        X_new = np.vstack([X_new, np.array([manual_row])])
    params = read_params(key, state["hp"])
    result = predict(key, params, X, y, groups, X_new)

    entries = []
    for i, value in enumerate(result["predicted"]):
        std = result["std"][i] if result["std"] else None
        entries.append(
            {
                "id": row_ids[i] if i < len(row_ids) else "Your values",
                "value": value,
                "shown": back_transform(value, state["yt"]),
                "low": back_transform(value - result["mae"], state["yt"]),
                "high": back_transform(value + result["mae"], state["yt"]),
                "std": std,
            }
        )
    manual_entry = entries.pop() if manual_row else None
    entries.sort(key=lambda e: e["value"])
    return {
        "rows": entries,
        "manual": manual_entry,
        "manual_values": typed,
        "manual_error": manual_error,
        "mae": result["mae"],
        "n_train": result["n_train"],
        "model": MODELS[key]["label"],
        "units": state["y"],
        "back": state["yt"] in ("none", "log10", "sqrt"),
        "more": int(missing.sum()) > MAX_PREDICTED_ROWS,
    }


@router.get("/ml-hub/config.json")
def ml_hub_config(request: Request):
    """The page's current settings as a file that Load configuration reads back."""
    redirect = require_login(request)
    if redirect:
        return redirect
    config = state_config(parse_state(request.query_params))
    headers = {"Content-Disposition": 'attachment; filename="ml-hub-config.json"'}
    return JSONResponse(config, headers=headers)


@router.post("/ml-hub/config")
async def ml_hub_load_config(request: Request):
    """Open the page with the settings of an uploaded configuration or run file."""
    redirect = require_login(request)
    if redirect:
        return redirect
    form = await request.form()
    upload = form.get("config_file")
    error = "Choose a configuration file to load."
    if upload is not None and hasattr(upload, "read"):
        data = await upload.read(MAX_CONFIG_BYTES + 1)
        try:
            if len(data) > MAX_CONFIG_BYTES:
                raise ConfigError("That file is too large to be a configuration.")
            try:
                parsed = json.loads(data)
            except ValueError as e:
                raise ConfigError("That file is not valid JSON.") from e
            state = load_config(parsed)
            return RedirectResponse(state_url(state), status_code=303)
        except ConfigError as e:
            error = str(e)
    allowed = get_allowed_projects(request)
    coatings, cells = load_tables(allowed)
    page = explore(coatings, cells, parse_state(request.query_params))
    return render(request, page, allowed, coatings, error=error)
