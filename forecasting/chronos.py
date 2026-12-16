"""Adapter for the pinned, pretrained Chronos-2 model running on a local CPU."""

import os
from datetime import timedelta
from importlib.metadata import version
from math import isfinite
from pathlib import Path
from shutil import copyfile

from forecasting.backtest import FORECAST_DAYS, ForecastInput, Quantiles
from forecasting.data import day_range

MODEL_ID = "amazon/chronos-2"
MODEL_REVISION = "29ec3766d36d6f73f0696f85560a422f50e8498c"


def preload_model(snapshot: Path) -> None:
    """Prepare and verify the pinned model during a container build."""
    files = ("config.json", "model.safetensors")
    local = all((snapshot / name).is_file() for name in files)
    if local:
        cache = Path(os.environ["HF_HOME"]) / "hub" / f"models--{MODEL_ID.replace('/', '--')}" / "snapshots" / MODEL_REVISION
        cache.mkdir(parents=True, exist_ok=True)
        for name in files:
            copyfile(snapshot / name, cache / name)
    ChronosCPU(1, offline=local)


class ChronosCPU:
    def __init__(self, threads: int, offline: bool = False):
        try:
            import pandas as pd
            import torch
            from chronos import Chronos2Pipeline
        except ImportError as exc:
            raise RuntimeError("Install requirements-forecast.txt for the Chronos-2 backtest") from exc
        torch.set_num_threads(threads)
        self.pd = pd
        self.pipeline = Chronos2Pipeline.from_pretrained(
            MODEL_ID, revision=MODEL_REVISION, device_map="cpu",
            local_files_only=offline, use_safetensors=True,
        )
        self.metadata = {
            "model_id": MODEL_ID, "revision": MODEL_REVISION, "device": "cpu", "threads": threads,
            "versions": {
                name: version(name) for name in
                ("chronos-forecasting", "torch", "pandas", "transformers", "huggingface-hub")
            },
        }

    def __call__(self, context: ForecastInput) -> tuple[Quantiles, ...]:
        return self.predict(context, FORECAST_DAYS)

    def predict(self, context: ForecastInput, days: int) -> tuple[Quantiles, ...]:
        frame = self.pd.DataFrame({
            "item_id": context.item_id,
            "timestamp": self.pd.to_datetime(list(context.dates)),
            "daily_cost": context.costs,
        })
        forecast = self.pipeline.predict_df(
            frame, id_column="item_id", timestamp_column="timestamp", target="daily_cost",
            prediction_length=days, freq="D", batch_size=1, cross_learning=False,
            quantile_levels=[0.1, 0.5, 0.9],
        ).sort_values("timestamp")
        dates = tuple(forecast["timestamp"].dt.date)
        expected = day_range(context.dates[-1] + timedelta(days=1), days)
        if dates != expected or set(forecast["item_id"]) != {context.item_id}:
            raise ValueError("Chronos-2 returned a different scope or forecast period")
        points = []
        for row in forecast[["0.1", "0.5", "0.9"]].itertuples(index=False, name=None):
            values = tuple(map(float, row))
            if not all(map(isfinite, values)):
                raise ValueError("Chronos-2 returned a non-finite prediction")
            # Keep the model's median when the reported interval crosses it.
            points.append(Quantiles(min(values), values[1], max(values)))
        return tuple(points)
