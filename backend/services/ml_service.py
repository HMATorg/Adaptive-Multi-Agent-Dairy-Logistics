"""Singleton wrapper around dairy_logistics_artifacts/inference_loader.py."""
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from backend.config import ARTIFACTS_DIR, REPORTS_DIR


def _load_dairy_ml_class():
    loader_path = ARTIFACTS_DIR / "inference_loader.py"
    spec = importlib.util.spec_from_file_location("dairy_inference_loader", str(loader_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load inference_loader.py from {loader_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DairyMLArtifacts


class MLService:
    """Provides demand forecasting, operational spoilage risk, and Track A lab spoilage prediction."""

    def __init__(self, artifacts_dir: Path = ARTIFACTS_DIR):
        DairyMLArtifacts = _load_dairy_ml_class()
        self.artifacts_dir = Path(artifacts_dir)
        self.artifacts = DairyMLArtifacts(str(self.artifacts_dir))

    def predict_demand(self, product_category: str, target_date: str) -> Dict[str, Any]:
        res = self.artifacts.predict_demand(product_category=product_category, target_date=target_date)
        res["predicted_weekly_demand_units"] = round(float(res["predicted_demand_units"]) * 7.0, 2)
        res["granularity"] = self.artifacts.demand_meta.get("granularity", "weekly_W-MON_daily_equivalent")
        return res

    def predict_demand_horizon(
        self,
        product_category: str,
        start_date: Optional[date] = None,
        horizon_days: int = 7,
    ) -> Dict[str, Any]:
        base_date = start_date or date.today()
        series: List[Dict[str, Any]] = []
        for offset in range(horizon_days):
            d = base_date + timedelta(days=offset)
            res = self.predict_demand(product_category=product_category, target_date=d.isoformat())
            series.append(res)

        values = [item["predicted_demand_units"] for item in series]
        peak_item = max(series, key=lambda x: x["predicted_demand_units"])
        avg_daily = round(sum(values) / max(len(values), 1), 2)
        return {
            "product_category": product_category,
            "start_date": base_date.isoformat(),
            "horizon_days": horizon_days,
            "model_used": self.artifacts.demand_meta["selected_model"],
            "dataset_source": self.artifacts.demand_meta.get("dataset_source", ""),
            "average_daily_demand": avg_daily,
            "predicted_weekly_demand_units": round(avg_daily * 7.0, 2),
            "total_horizon_demand": round(sum(values), 2),
            "peak_day": peak_item["target_date"],
            "peak_demand_units": peak_item["predicted_demand_units"],
            "daily_forecast": series,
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
        res = self.artifacts.predict_spoilage_operational(
            product_category=product_category,
            storage_temp_c=storage_temp_c,
            storage_duration_days=storage_duration_days,
            days_until_expiry=days_until_expiry,
            shelf_life_days=shelf_life_days,
            is_simulated_temp=is_simulated_temp,
        )
        if days_until_expiry <= 0:
            res["risk_level"] = "High Risk"
            res["probabilities"] = {"Low Risk": 0.0, "Medium Risk": 0.0, "High Risk": 1.0}
            res["expired_override"] = True
        else:
            res["expired_override"] = False
        spec = self.artifacts.spoilage_ops_meta["cold_chain_specs"][product_category]
        res["optimal_temp_range_c"] = [spec["opt_min_c"], spec["opt_max_c"]]
        res["transparency_notice"] = self.artifacts.spoilage_ops_meta.get("transparency_notice", "")
        return res

    def predict_spoilage_lab(
        self,
        pH: float,
        Temperature: float,
        Taste: int,
        Odor: int,
        Fat: int,
        Turbidity: int,
        Color: int,
    ) -> Dict[str, Any]:
        """Track A: Authentic Kaggle Milk Quality physicochemical classifier."""
        row = {
            "pH": float(pH),
            "Temperature": float(Temperature),
            "Taste": int(Taste),
            "Odor": int(Odor),
            "Fat": int(Fat),
            "Turbidity": int(Turbidity),
            "Color": int(Color),
        }
        df_row = pd.DataFrame([row])
        pred_idx = int(self.artifacts.spoilage_lab_model.predict(df_row)[0])
        probs = self.artifacts.spoilage_lab_model.predict_proba(df_row)[0]
        label_map = self.artifacts.spoilage_lab_meta["label_mapping"]
        return {
            "track": "Track A (Authentic Milk Quality Benchmark)",
            "risk_level": label_map[str(pred_idx)],
            "probabilities": {label_map[str(i)]: round(float(probs[i]), 4) for i in range(len(probs))},
            "inputs": row,
            "model_used": self.artifacts.spoilage_lab_meta["selected_model"],
            "dataset_source": self.artifacts.spoilage_lab_meta["dataset_source"],
            "is_simulated_data": False,
        }

    def get_model_reports(self) -> Dict[str, Any]:
        summary_path = REPORTS_DIR / "training_summary_report.json"
        with open(summary_path, "r", encoding="utf-8") as f:
            summary = json.load(f)
        return {
            "training_summary": summary,
            "demand_metadata": self.artifacts.demand_meta,
            "spoilage_operational_metadata": self.artifacts.spoilage_ops_meta,
            "spoilage_lab_metadata": self.artifacts.spoilage_lab_meta,
            "report_images": {
                "demand_evaluation": "/reports/demand_evaluation.png",
                "spoilage_operational_cm": "/reports/spoilage_operational_cm.png",
                "spoilage_lab_cm": "/reports/spoilage_lab_cm.png",
            },
        }


_ml_service_instance: Optional[MLService] = None


def get_ml_service() -> MLService:
    global _ml_service_instance
    if _ml_service_instance is None:
        _ml_service_instance = MLService()
    return _ml_service_instance
