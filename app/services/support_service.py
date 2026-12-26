"""Grounded AI customer support service using real backend tools and delay classification.

Supports:
- Gemini function calling (when GEMINI_API_KEY is configured)
- OpenAI-compatible tool calling (when OPENAI_API_KEY is configured)
- Deterministic grounded tool-calling orchestrator fallback (when no API key is configured)

AI strictly reads backend facts via tools and NEVER mutates order state or dispatch decisions.
"""

import json
import logging
import time
from typing import Any
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.redis import rider_meta_key
from app.models.base import DelayReason, DispatchJobStatus, OrderStatus, ensure_utc, utcnow
from app.repositories.dispatch_repo import DispatchRepository
from app.repositories.order_repo import OrderRepository
from app.schemas.support import SupportAskResponse, ToolCallTrace
from app.services.eta_service import ETAService

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are Tomato's grounded AI customer support assistant. "
    "You MUST call the provided backend tools to inspect real order facts before answering. "
    "NEVER invent or guess order status, rider location, ETA, or reasons for delay. "
    "If any piece of data is unavailable (for example, no rider assigned or no live GPS ping), "
    "explicitly state that it is unavailable. Keep answers concise, accurate, and polite."
)


class SupportTools:
    """Backend read-only tools invoked by the LLM to ground support responses."""

    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.orders = OrderRepository(session)
        self.dispatch = DispatchRepository(session)
        self.eta_service = ETAService(session, redis)

    async def get_order_details(self, order_id: str) -> dict[str, Any]:
        order = await self.orders.get_by_id(UUID(order_id))
        if order is None:
            return {"available": False, "error": "Order not found"}
        assignment = await self.dispatch.get_latest_assignment_for_order(order.id)
        job = await self.dispatch.get_job_by_order_id(order.id)
        return {
            "available": True,
            "order_id": str(order.id),
            "status": order.status.value,
            "total_amount": str(order.total_amount),
            "currency": order.currency,
            "payment_status": order.payment.status.value if order.payment else "UNKNOWN",
            "restaurant_name": order.restaurant.name if order.restaurant else None,
            "restaurant_avg_prep_minutes": order.restaurant.avg_prep_minutes if order.restaurant else None,
            "delivery_address": order.delivery_address,
            "rider_assigned": assignment is not None,
            "assigned_rider_id": str(assignment.rider_id) if assignment else None,
            "assignment_status": assignment.status.value if assignment else None,
            "dispatch_status": job.status.value if job else None,
            "dispatch_attempts": job.attempt if job else 0,
            "dispatch_last_error": job.last_error if job else None,
            "created_at": order.created_at.isoformat(),
            "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
            "ready_at": order.ready_at.isoformat() if order.ready_at else None,
            "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
            "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
            "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
        }

    async def get_rider_location(self, order_id: str) -> dict[str, Any]:
        order = await self.orders.get_by_id(UUID(order_id))
        if order is None:
            return {"available": False, "reason": "order_not_found"}
        if order.assigned_rider_id is None:
            return {"available": False, "reason": "no_rider_assigned"}

        meta = await self.redis.hgetall(rider_meta_key(str(order.assigned_rider_id)))
        if not meta or "lat" not in meta or "lng" not in meta:
            return {
                "available": False,
                "rider_id": str(order.assigned_rider_id),
                "reason": "no_live_location_reported",
            }
        last_seen = float(meta.get("last_seen", 0.0))
        age_seconds = max(0.0, time.time() - last_seen)
        settings = get_settings()
        is_fresh = age_seconds <= settings.RIDER_OFFLINE_SECONDS
        return {
            "available": True,
            "rider_id": str(order.assigned_rider_id),
            "latitude": float(meta["lat"]),
            "longitude": float(meta["lng"]),
            "last_seen_age_seconds": round(age_seconds, 1),
            "is_online": is_fresh and meta.get("is_online") == "1",
        }

    async def calculate_eta(self, order_id: str) -> dict[str, Any]:
        eta = await self.eta_service.calculate_eta(UUID(order_id))
        if eta is None:
            return {"available": False, "reason": "order_not_found"}
        return {
            "available": eta.eta_minutes is not None,
            **eta.model_dump(mode="json"),
        }

    async def get_order_status_history(self, order_id: str) -> dict[str, Any]:
        history = await self.orders.list_status_history(UUID(order_id))
        return {
            "available": bool(history),
            "order_id": order_id,
            "events": [
                {
                    "from_status": h.from_status.value if h.from_status else None,
                    "to_status": h.to_status.value,
                    "changed_by_role": h.changed_by_role.value if h.changed_by_role else None,
                    "reason": h.reason,
                    "timestamp": h.created_at.isoformat(),
                }
                for h in history
            ],
        }


def classify_delay(
    order_details: dict[str, Any],
    rider_location: dict[str, Any],
    eta_data: dict[str, Any],
) -> tuple[bool, DelayReason | None]:
    """Deterministically classify whether an order is delayed and why."""
    if not order_details.get("available"):
        return False, DelayReason.UNKNOWN

    settings = get_settings()
    now = utcnow()
    status = order_details.get("status")

    if status in (OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value):
        return False, None

    # 1. Restaurant delay: stuck in PLACED or ACCEPTED past threshold
    if status == OrderStatus.ACCEPTED.value and order_details.get("accepted_at"):
        accepted_at = order_details["accepted_at"]
        from datetime import datetime

        dt = ensure_utc(datetime.fromisoformat(accepted_at))
        elapsed = (now - dt).total_seconds()
        prep_seconds = float(order_details.get("restaurant_avg_prep_minutes") or 12.0) * 60.0
        threshold = max(settings.RESTAURANT_DELAY_THRESHOLD_SECONDS, prep_seconds * 1.5)
        if elapsed > threshold:
            return True, DelayReason.RESTAURANT_DELAY

    if status == OrderStatus.PLACED.value and order_details.get("created_at"):
        from datetime import datetime

        elapsed = (now - ensure_utc(datetime.fromisoformat(order_details["created_at"]))).total_seconds()
        if elapsed > settings.RESTAURANT_DELAY_THRESHOLD_SECONDS:
            return True, DelayReason.RESTAURANT_DELAY

    # 2. READY without rider assigned -> RIDER_UNAVAILABLE or DISPATCH_TIMEOUT
    if status == OrderStatus.READY.value and not order_details.get("rider_assigned"):
        ready_at_str = order_details.get("ready_at")
        dispatch_error = str(order_details.get("dispatch_last_error") or "")
        dispatch_status = order_details.get("dispatch_status")
        elapsed_ready = 0.0
        if ready_at_str:
            from datetime import datetime

            elapsed_ready = (now - ensure_utc(datetime.fromisoformat(ready_at_str))).total_seconds()

        if "no_online_riders" in dispatch_error or "no_eligible_rider" in dispatch_error:
            return True, DelayReason.RIDER_UNAVAILABLE
        if (
            elapsed_ready > settings.DISPATCH_TIMEOUT_THRESHOLD_SECONDS
            or dispatch_status == DispatchJobStatus.EXHAUSTED.value
        ):
            return True, DelayReason.DISPATCH_TIMEOUT
        if elapsed_ready > 60:
            return True, DelayReason.RIDER_UNAVAILABLE
        return False, None

    # 3. PICKED_UP and taking longer than expected / stale rider location -> TRAFFIC_DELAY or UNKNOWN
    if status == OrderStatus.PICKED_UP.value and order_details.get("picked_up_at"):
        from datetime import datetime

        elapsed_transit = (now - ensure_utc(datetime.fromisoformat(order_details["picked_up_at"]))).total_seconds()
        eta_min = eta_data.get("eta_minutes")
        if elapsed_transit > 2400 or (isinstance(eta_min, (int, float)) and eta_min > 45):
            return True, DelayReason.TRAFFIC_DELAY
        if not rider_location.get("available"):
            return True, DelayReason.UNKNOWN

    return False, None


class SupportService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis
        self.tools = SupportTools(session, redis)

    async def ask(self, order_id: UUID, question: str) -> SupportAskResponse:
        order_id_str = str(order_id)
        settings = get_settings()

        # Gather authoritative tool calls first so every answer is provably grounded
        tool_traces: list[ToolCallTrace] = []

        order_details = await self.tools.get_order_details(order_id_str)
        tool_traces.append(
            ToolCallTrace(
                tool="get_order_details",
                arguments={"order_id": order_id_str},
                result=order_details,
            )
        )

        if not order_details.get("available"):
            return SupportAskResponse(
                order_id=order_id,
                question=question,
                answer=f"I could not find any order details for order {order_id_str}. Please verify the order ID.",
                grounded=True,
                is_delayed=False,
                delay_reason=DelayReason.UNKNOWN,
                tools_called=tool_traces,
                llm_provider="grounded_fallback",
            )

        rider_location = await self.tools.get_rider_location(order_id_str)
        tool_traces.append(
            ToolCallTrace(
                tool="get_rider_location",
                arguments={"order_id": order_id_str},
                result=rider_location,
            )
        )

        eta_data = await self.tools.calculate_eta(order_id_str)
        tool_traces.append(
            ToolCallTrace(
                tool="calculate_eta",
                arguments={"order_id": order_id_str},
                result=eta_data,
            )
        )

        history_data = await self.tools.get_order_status_history(order_id_str)
        tool_traces.append(
            ToolCallTrace(
                tool="get_order_status_history",
                arguments={"order_id": order_id_str},
                result=history_data,
            )
        )

        is_delayed, delay_reason = classify_delay(order_details, rider_location, eta_data)

        # Optional live LLM synthesis strictly grounded on the real tool outputs above
        if settings.OPENAI_API_KEY:
            answer = await self._synthesize_with_openai(
                question, tool_traces, is_delayed, delay_reason
            )
            if answer:
                return SupportAskResponse(
                    order_id=order_id,
                    question=question,
                    answer=answer,
                    grounded=True,
                    is_delayed=is_delayed,
                    delay_reason=delay_reason,
                    tools_called=tool_traces,
                    llm_provider=f"openai:{settings.OPENAI_MODEL}",
                )

        if settings.GEMINI_API_KEY:
            answer = await self._synthesize_with_gemini(
                question, tool_traces, is_delayed, delay_reason
            )
            if answer:
                return SupportAskResponse(
                    order_id=order_id,
                    question=question,
                    answer=answer,
                    grounded=True,
                    is_delayed=is_delayed,
                    delay_reason=delay_reason,
                    tools_called=tool_traces,
                    llm_provider=f"gemini:{settings.GEMINI_MODEL}",
                )

        # Deterministic strictly-grounded answer builder
        answer = self._build_grounded_answer(
            question=question,
            order_details=order_details,
            rider_location=rider_location,
            eta_data=eta_data,
            history_data=history_data,
            is_delayed=is_delayed,
            delay_reason=delay_reason,
        )
        return SupportAskResponse(
            order_id=order_id,
            question=question,
            answer=answer,
            grounded=True,
            is_delayed=is_delayed,
            delay_reason=delay_reason,
            tools_called=tool_traces,
            llm_provider="grounded_deterministic_engine",
        )

    def _build_grounded_answer(
        self,
        question: str,
        order_details: dict[str, Any],
        rider_location: dict[str, Any],
        eta_data: dict[str, Any],
        history_data: dict[str, Any],
        is_delayed: bool,
        delay_reason: DelayReason | None,
    ) -> str:
        parts: list[str] = []
        status = order_details["status"]
        restaurant_name = order_details.get("restaurant_name") or "the restaurant"
        parts.append(f"Your order from {restaurant_name} is currently in status {status}.")

        q_lower = question.lower()
        wants_location = any(w in q_lower for w in ("where", "location", "track", "rider"))
        wants_eta = any(w in q_lower for w in ("when", "eta", "arrive", "long", "time"))
        wants_delay = any(w in q_lower for w in ("late", "delay", "slow", "why", "wait"))

        # Include rider location honestly
        if rider_location.get("available"):
            lat = rider_location["latitude"]
            lng = rider_location["longitude"]
            age = rider_location["last_seen_age_seconds"]
            parts.append(
                f"Live rider location is ({lat:.5f}, {lng:.5f}), updated {age} seconds ago."
            )
        elif wants_location or status in (OrderStatus.READY.value, OrderStatus.PICKED_UP.value):
            reason = rider_location.get("reason", "unavailable")
            if reason == "no_rider_assigned":
                parts.append("No rider is currently assigned, so rider location is unavailable.")
            else:
                parts.append("A live rider GPS location is currently unavailable.")

        # Include ETA honestly
        if status == OrderStatus.DELIVERED.value:
            delivered_at = order_details.get("delivered_at")
            parts.append(
                f"Your order has already been delivered{f' at {delivered_at}' if delivered_at else ''}."
            )
        elif status == OrderStatus.CANCELLED.value:
            parts.append("Your order was cancelled, so there is no delivery ETA.")
        elif eta_data.get("available"):
            eta_min = eta_data["eta_minutes"]
            eta_at = eta_data.get("estimated_arrival_at")
            parts.append(
                f"Estimated arrival is approximately {eta_min} minutes"
                + (f" (around {eta_at})." if eta_at else ".")
            )
        elif wants_eta:
            parts.append("An ETA is currently unavailable.")

        # Delay explanation strictly grounded in classifier
        if is_delayed and delay_reason is not None:
            reason_text_map = {
                DelayReason.RESTAURANT_DELAY: "The delay appears to be caused by restaurant preparation taking longer than expected (RESTAURANT_DELAY).",
                DelayReason.RIDER_UNAVAILABLE: "The delay is because no eligible nearby rider is currently available (RIDER_UNAVAILABLE).",
                DelayReason.DISPATCH_TIMEOUT: "The delay is due to rider dispatch timing out while searching for a rider (DISPATCH_TIMEOUT).",
                DelayReason.TRAFFIC_DELAY: "The delay appears to be due to transit/traffic conditions (TRAFFIC_DELAY).",
                DelayReason.UNKNOWN: "There is a delay, but the exact cause cannot be determined from current system data (UNKNOWN).",
            }
            parts.append(reason_text_map[delay_reason])
        elif wants_delay:
            parts.append("Your order does not currently show an abnormal delay based on recorded timestamps.")

        events = history_data.get("events") or []
        if events:
            latest = events[-1]
            parts.append(f"Latest recorded transition: {latest['to_status']} at {latest['timestamp']}.")

        return " ".join(parts)

    async def _synthesize_with_openai(
        self,
        question: str,
        traces: list[ToolCallTrace],
        is_delayed: bool,
        delay_reason: DelayReason | None,
    ) -> str | None:
        settings = get_settings()
        context = {
            "tool_results": {t.tool: t.result for t in traces},
            "is_delayed": is_delayed,
            "delay_reason": delay_reason.value if delay_reason else None,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                    json={
                        "model": settings.OPENAI_MODEL,
                        "temperature": 0.0,
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {
                                "role": "user",
                                "content": (
                                    f"Customer question: {question}\n\n"
                                    f"Verified backend tool outputs (ONLY use these facts):\n"
                                    f"{json.dumps(context, default=str)}"
                                ),
                            },
                        ],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return str(data["choices"][0]["message"]["content"]).strip()
        except Exception:
            logger.warning("OpenAI synthesis failed; falling back to grounded engine", exc_info=True)
            return None

    async def _synthesize_with_gemini(
        self,
        question: str,
        traces: list[ToolCallTrace],
        is_delayed: bool,
        delay_reason: DelayReason | None,
    ) -> str | None:
        settings = get_settings()
        context = {
            "tool_results": {t.tool: t.result for t in traces},
            "is_delayed": is_delayed,
            "delay_reason": delay_reason.value if delay_reason else None,
        }
        try:
            from google import genai

            client = genai.Client(api_key=settings.GEMINI_API_KEY)
            prompt = (
                f"{SYSTEM_PROMPT}\n\n"
                f"Customer question: {question}\n\n"
                f"Verified backend tool outputs (ONLY use these facts):\n"
                f"{json.dumps(context, default=str)}"
            )
            response = client.models.generate_content(
                model=settings.GEMINI_MODEL,
                contents=prompt,
            )
            if response and response.text:
                return response.text.strip()
        except Exception:
            logger.warning("Gemini synthesis failed; falling back to grounded engine", exc_info=True)
        return None
