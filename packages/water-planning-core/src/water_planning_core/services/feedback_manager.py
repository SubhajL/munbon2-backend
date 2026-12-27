"""Feedback manager service decoupled from service globals."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import structlog

from .integration_client import IntegrationClient

logger = structlog.get_logger(__name__)


class FeedbackService:
    """DI-decoupled manager for delivery performance feedback."""

    def __init__(
        self,
        *,
        db_manager: Optional[Any] = None,
        integration_client: Optional[IntegrationClient] = None,
        db_manager_factory: Optional[Callable[[], Any]] = None,
        integration_client_factory: Optional[Callable[[], IntegrationClient]] = None,
    ) -> None:
        if db_manager is not None:
            self.db = db_manager
        elif callable(db_manager_factory):
            self.db = db_manager_factory()
        else:
            self.db = None

        if integration_client is not None:
            self.client = integration_client
        elif callable(integration_client_factory):
            self.client = integration_client_factory()
        else:
            raise ValueError(
                "FeedbackService requires integration_client or integration_client_factory"
            )

        self.logger = logger.bind(service="feedback_manager")
        self._performance_data = defaultdict(list)
        self._weekly_summaries = {}

    async def get_section_performance(
        self,
        section_id: str,
        weeks: int = 4,
    ) -> List[Dict]:
        """Get historical performance data for a section"""
        performances = []
        current_week = int(datetime.utcnow().strftime("%V"))
        current_year = datetime.utcnow().year

        for i in range(weeks):
            week_num = current_week - i
            if week_num <= 0:
                week_num += 52
                year = current_year - 1
            else:
                year = current_year

            week_str = f"{year}-W{week_num:02d}"
            planned = 15000 + (i * 1000)
            efficiency = 0.95 - (i * 0.02)
            delivered = planned * efficiency

            performances.append(
                {
                    "section_id": section_id,
                    "week": week_str,
                    "planned_m3": planned,
                    "delivered_m3": delivered,
                    "efficiency": efficiency,
                    "deficit_m3": planned - delivered,
                    "delivery_times": [
                        datetime.utcnow() - timedelta(days=7 * i, hours=8),
                        datetime.utcnow() - timedelta(days=7 * i - 2, hours=14),
                    ],
                    "average_flow_m3s": 2.5,
                }
            )

        return performances

    async def update_section_delivery(
        self,
        week: str,
        section_id: str,
        delivered_m3: float,
        efficiency: float,
    ) -> bool:
        """Update delivery performance for a section"""
        try:
            performance = {
                "section_id": section_id,
                "week": week,
                "delivered_m3": delivered_m3,
                "efficiency": efficiency,
                "timestamp": datetime.utcnow(),
            }
            self._performance_data[section_id].append(performance)
            await self._update_ros_delivery(section_id, delivered_m3, week)
            await self._update_water_accounting(section_id, delivered_m3, efficiency)
            self.logger.info(
                "Delivery feedback updated",
                section_id=section_id,
                week=week,
                delivered_m3=delivered_m3,
                efficiency=efficiency,
            )
            return True
        except Exception as e:
            self.logger.error(
                "Failed to update delivery feedback", error_type=type(e).__name__
            )
            return False

    async def get_weekly_summary(self, week: str) -> Optional[Dict]:
        """Get aggregated performance summary for a week"""
        if week in self._weekly_summaries:
            return self._weekly_summaries[week]

        sections_data = []
        total_planned = 0
        total_delivered = 0

        for zone in [2, 3, 5, 6]:
            for section in ["A", "B", "C", "D"]:
                section_id = f"Zone_{zone}_Section_{section}"
                planned = 15000 + (zone * 500)
                efficiency = 0.90 + (zone * 0.01)
                delivered = planned * efficiency

                sections_data.append(
                    {
                        "section_id": section_id,
                        "planned": planned,
                        "delivered": delivered,
                        "efficiency": efficiency,
                    }
                )
                total_planned += planned
                total_delivered += delivered

        summary = {
            "week": week,
            "total_planned_m3": total_planned,
            "total_delivered_m3": total_delivered,
            "overall_efficiency": total_delivered / total_planned
            if total_planned > 0
            else 0,
            "sections_served": len(sections_data),
            "sections_with_deficit": sum(
                1 for s in sections_data if s["delivered"] < s["planned"]
            ),
        }

        self._weekly_summaries[week] = summary
        return summary

    async def process_delivery_feedback(self, feedback: Dict) -> Dict:
        """Process comprehensive delivery feedback from field operations"""
        week = feedback["week"]
        sections = feedback["sections"]
        gate_performances = feedback.get("gate_performances", {})

        results = {
            "processed_sections": 0,
            "failed_sections": [],
            "average_efficiency": 0,
            "total_deficit_m3": 0,
        }
        total_efficiency = 0

        for section_data in sections:
            for section_id, delivered_m3 in section_data.items():
                planned_m3 = delivered_m3 / 0.9
                efficiency = delivered_m3 / planned_m3
                success = await self.update_section_delivery(
                    week, section_id, delivered_m3, efficiency
                )
                if success:
                    results["processed_sections"] += 1
                    total_efficiency += efficiency
                    results["total_deficit_m3"] += planned_m3 - delivered_m3
                else:
                    results["failed_sections"].append(section_id)

        if results["processed_sections"] > 0:
            results["average_efficiency"] = (
                total_efficiency / results["processed_sections"]
            )

        for gate_id, gate_efficiency in gate_performances.items():
            await self._update_gate_performance(gate_id, gate_efficiency, week)

        self.logger.info(
            "Delivery feedback processed",
            week=week,
            sections_processed=results["processed_sections"],
            average_efficiency=results["average_efficiency"],
        )
        return results

    async def _update_ros_delivery(
        self,
        section_id: str,
        delivered_m3: float,
        week: str,
    ) -> None:
        """Update ROS service with actual water delivered"""
        self.logger.info(
            "ROS delivery update",
            section_id=section_id,
            delivered_m3=delivered_m3,
            week=week,
        )

    async def _update_water_accounting(
        self,
        section_id: str,
        delivered_m3: float,
        efficiency: float,
    ) -> None:
        """Update water accounting service with delivery data"""
        losses_m3 = delivered_m3 * (1 - efficiency)
        accounting_data = {
            "section_id": section_id,
            "delivered_m3": delivered_m3,
            "losses_m3": losses_m3,
            "efficiency": efficiency,
            "timestamp": datetime.utcnow().isoformat(),
        }
        self.logger.info("Water accounting update", **accounting_data)

    async def _update_gate_performance(
        self,
        gate_id: str,
        efficiency: float,
        week: str,
    ) -> None:
        """Update gate performance metrics"""
        gate_performance = {
            "gate_id": gate_id,
            "efficiency": efficiency,
            "week": week,
            "timestamp": datetime.utcnow(),
        }
        self.logger.info("Gate performance update", **gate_performance)

    async def generate_performance_report(
        self,
        start_week: str,
        end_week: str,
    ) -> Dict:
        """Generate comprehensive performance report for a date range"""
        return {
            "period": f"{start_week} to {end_week}",
            "total_sections": 0,
            "total_delivered_m3": 0,
            "total_planned_m3": 0,
            "overall_efficiency": 0,
            "sections_by_efficiency": {
                "excellent": 0,
                "good": 0,
                "fair": 0,
                "poor": 0,
            },
            "deficit_sections": [],
        }

    async def calculate_deficit_carryforward(
        self,
        section_id: str,
        current_week: str,
    ) -> float:
        """Calculate accumulated deficit to carry forward"""
        performances = await self.get_section_performance(section_id, weeks=4)
        weighted_deficit = 0
        for i, perf in enumerate(performances):
            age_factor = 1 - (i * 0.2)
            weighted_deficit += perf["deficit_m3"] * age_factor
        return weighted_deficit
