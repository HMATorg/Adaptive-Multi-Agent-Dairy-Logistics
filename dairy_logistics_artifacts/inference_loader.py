import json
import os
from datetime import datetime
from typing import Any, Dict, Optional

import joblib
import numpy as np
import pandas as pd


class DairyMLArtifacts:
    """Drop-in ML inference service for the FastAPI + LangGraph backend."""

    def __init__(self, artifacts_dir: str = "artifacts"):
        self.artifacts_dir = artifacts_dir
        self.demand_model = joblib.load(os.path.join(artifacts_dir, "demand", "demand_model.joblib"))
        with open(os.path.join(artifacts_dir, "demand", "demand_metadata.json"), "r") as f:
            self.demand_meta = json.load(f)

        self.spoilage_ops_model = joblib.load(
            os.path.join(artifacts_dir, "spoilage", "spoilage_operational_model.joblib")
        )
        with open(os.path.join(artifacts_dir, "spoilage", "spoilage_operational_metadata.json"), "r") as f:
            self.spoilage_ops_meta = json.load(f)

        self.spoilage_lab_model = joblib.load(
            os.path.join(artifacts_dir, "spoilage", "spoilage_lab_model.joblib")
        )
        with open(os.path.join(artifacts_dir, "spoilage", "spoilage_lab_metadata.json"), "r") as f:
            self.spoilage_lab_meta = json.load(f)

    def predict_demand(
        self,
        product_category: str,
        target_date: str,
        avg_price: Optional[float] = None,
        lag_1: Optional[float] = None,
        lag_7: Optional[float] = None,
        lag_14: Optional[float] = None,
        rolling_mean_7: Optional[float] = None,
        rolling_std_7: Optional[float] = None,
        rolling_mean_14: Optional[float] = None,
    ) -> Dict[str, Any]:
        if product_category not in self.demand_meta["supported_products"]:
            raise ValueError(f"Unsupported product '{product_category}'. Expected one of {self.demand_meta['supported_products']}.")

        dt = pd.to_datetime(target_date)
        base = self.demand_meta["cold_start_product_baselines"][product_category]

        row = {
            "product_category": product_category,
            "year": dt.year,
            "month": dt.month,
            "day": dt.day,
            "dayofweek": dt.dayofweek,
            "dayofyear": dt.dayofyear,
            "is_weekend": int(dt.dayofweek >= 5),
            "month_sin": float(np.sin(2 * np.pi * dt.month / 12.0)),
            "month_cos": float(np.cos(2 * np.pi * dt.month / 12.0)),
            "dow_sin": float(np.sin(2 * np.pi * dt.dayofweek / 7.0)),
            "dow_cos": float(np.cos(2 * np.pi * dt.dayofweek / 7.0)),
            "avg_price": float(avg_price if avg_price is not None else base["avg_price"]),
            "lag_1": float(lag_1 if lag_1 is not None else base["lag_1"]),
            "lag_7": float(lag_7 if lag_7 is not None else base["lag_7"]),
            "lag_14": float(lag_14 if lag_14 is not None else base["lag_14"]),
            "rolling_mean_7": float(rolling_mean_7 if rolling_mean_7 is not None else base["rolling_mean_7"]),
            "rolling_std_7": float(rolling_std_7 if rolling_std_7 is not None else base["rolling_std_7"]),
            "rolling_mean_14": float(rolling_mean_14 if rolling_mean_14 is not None else base["rolling_mean_14"]),
        }
        pred = float(np.clip(self.demand_model.predict(pd.DataFrame([row]))[0], 0.0, None))
        return {
            "product_category": product_category,
            "target_date": str(dt.date()),
            "predicted_demand_units": round(pred, 2),
            "model_used": self.demand_meta["selected_model"],
        }

    def predict_spoilage_operational(
        self,
        product_category: str,
        storage_temp_c: float,
        storage_duration_days: int,
        days_until_expiry: int,
        shelf_life_days: Optional[int] = None,
        is_simulated_temp: bool = True,
    ) -> Dict[str, Any]:
        specs = self.spoilage_ops_meta["cold_chain_specs"]
        if product_category not in specs:
            raise ValueError(f"Unsupported product '{product_category}'.")

        spec = specs[product_category]
        shelf_life = int(shelf_life_days or spec["typical_shelf_days"])
        temp_dev = max(0.0, float(storage_temp_c) - float(spec["opt_max_c"]))
        shelf_ratio = float(storage_duration_days) / max(shelf_life, 1)

        row = {
            "product_category": product_category,
            "storage_temp_c": float(storage_temp_c),
            "storage_duration_days": int(storage_duration_days),
            "days_until_expiry": int(days_until_expiry),
            "shelf_life_days": shelf_life,
            "temp_deviation_c": round(temp_dev, 2),
            "shelf_used_ratio": round(shelf_ratio, 4),
        }
        df_row = pd.DataFrame([row])
        pred_idx = int(self.spoilage_ops_model.predict(df_row)[0])
        probs = self.spoilage_ops_model.predict_proba(df_row)[0]
        label_map = self.spoilage_ops_meta["label_mapping"]

        return {
            "product_category": product_category,
            "risk_level": label_map[str(pred_idx)],
            "probabilities": {
                label_map[str(i)]: round(float(probs[i]), 4) for i in range(len(probs))
            },
            "temp_deviation_c": round(temp_dev, 2),
            "is_simulated_data": bool(is_simulated_temp),
            "model_used": self.spoilage_ops_meta["selected_model"],
        }
