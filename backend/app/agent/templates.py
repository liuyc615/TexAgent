from typing import NamedTuple

from app.agent.entities import consultation_topic, needs_wash_review, product_ids
from app.agent.state import WorkflowState
from app.core.timezone import parse_time
from app.services import service_guidance
from app.services.service_guidance import Guidance


class RuleDraft(NamedTuple):
    text: str
    route: str
    references: list[str]
    reason: str | None
    guidance: Guidance | None


def rule_draft(state: WorkflowState) -> RuleDraft:
    route_name = state["route"]
    reply: str
    used_refs: list[str] = []
    reason = None
    order_result = next(
        (item for item in state["evidence"] if item["kind"] == "order" and item["status"] == "ok"),
        None,
    )
    guidance = None
    if (
        route_name == "review"
        and state.get("complexity") != "complex"
        and not state["additional_intents"]
        and (state["intent"] in {"cert", "after_sales"}
             or consultation_topic(state["message"].content))
    ):
        guidance = service_guidance.select_guidance(
            state["intent"], state["message"].content, state["evidence"], state["evidence_refs"]
        )
        reason = "PUBLIC_CHECKLIST" if guidance else "CHECKLIST_UNAVAILABLE"
    if guidance:
        guidance = service_guidance.tailor_guidance(guidance, state, order_result)
        return RuleDraft(guidance.text, "review", [guidance.reference], reason, guidance)
    if route_name == "review" and len(product_ids(state["message"].content)) > 1:
        return RuleDraft("涉及多个型号，请先确认型号，由客服逐项核实。", "review", [], "MULTIPLE_PRODUCTS", None)
    if state.get("complexity") == "complex":
        reason = state.get("plan_error")
        if reason:
            reply = (
                "请补充相关的型号、色号或订单号，方便客服逐项核实。"
                if reason == "PLAN_MISSING_FIELDS"
                else "本次查询未能完整核实，需客服逐项确认后再回复。"
            )
        else:
            parts = []
            for item in state["evidence"]:
                if item["kind"] == "stock":
                    parts.append(f"当前可用库存为 {item['available_quantity']} 米。")
                elif item["kind"] == "order":
                    parts.append(f"订单当前进度为“{item['stage']}”。")
            if state.get("spec_check"):
                parts.append(state["spec_check"]["reply"])
            if any(r["status"] == "condition_not_met" for r in state["plan_results"]):
                parts.append("未满足库存条件，未继续后续查询。")
            reply = "".join(parts) + "以上信息需客服复核。"
            used_refs = [
                ref
                for ref in state["evidence_refs"]
                if ref.startswith(("inventory:", "order:"))
                or ref in state.get("spec_check", {}).get("by_ref", {})
            ]
    elif state["additional_intents"] and route_name == "review" and state["intent"] != "quality":
        if state["intent"] == "delivery" and "stock" in state["additional_intents"]:
            reply = "库存结果需客服核对，交期承诺需人工确认，暂时无法保证明早到货。"
        else:
            reply = "您同时提出了多个问题，我已整理相关信息，客服会逐项核对后统一回复。"
    elif state["intent"] == "spec" and state.get("spec_check") and route_name in {"auto", "review"}:
        reply = state["spec_check"]["reply"]
        used_refs = list(state["spec_check"]["by_ref"])
    elif route_name in {"review", "handoff", "human_only"}:
        stock_result = next((item for item in state["evidence"] if item["kind"] == "stock"), None)
        order_unavailable = any(
            item.get("kind") == "order" and item.get("status") == "unavailable"
            for item in state["evidence"]
        )
        if state["intent"] == "stock" and stock_result:
            if stock_result.get("status") == "stale":
                reply = "这条库存数据更新时间较早，库存待核实，我先请客服同事核实最新情况。"
            elif stock_result.get("status") == "timeout":
                reply = "库存查询失败，暂时无法确认可用数量，请客服核实后再回复。"
            elif stock_result.get("status") == "not_found":
                reply = "未查到记录：该型号和色号当前没有可用库存信息，我先请客服核实后再回复。"
        elif state["intent"] == "order" and order_unavailable:
            reply = "暂时无法核对该订单，请先核实身份和订单编号，再由客服确认。"
        elif state["intent"] == "quality":
            quality_text = state["message"].content
            if needs_wash_review(quality_text):
                reply = (
                    "请补充洗涤条件、测试前后尺寸和样布标签，"
                    "技术质检会对照标准复核。复核完成前暂不判断是否超标或原因，之后再向您反馈。"
                )
            elif service_guidance.color_review(state):
                reply = (
                    "不同光源会影响颜色观感。请提供实物与确认样在同一光源下的对比图和样布标签，"
                    "技术质检会核对确认样与留样。复核完成前暂不判断原因或责任。"
                )
            else:
                reply = (
                    "请提供问题描述、样布标签和相关照片，"
                    "技术质检会对照确认样与留样复核，复核完成前暂不判断原因或责任。"
                )
        elif state["intent"] == "cert":
            reply = "暂时没有可确认的资料，需请客服重新核对认证范围或核实报告后再回复。"
        elif state["intent"] == "after_sales":
            reply = "售后申请需人工核实。您可以先提供问题描述、照片和样布标签，方便客服了解情况。"
            if "工单" in state["message"].content:
                reply += "客服核实后可整理工单草稿。"
        if state["intent"] in {"order", "delivery"} and order_result:
            used_refs = [f"order:{order_result['order_id']}"]
            eta = (
                f"，系统记录的预计日期为 {order_result['estimated_date']}"
                if order_result.get("estimated_date")
                else ""
            )
            if state["intent"] == "delivery":
                reply = (
                    f"交期未确认，系统记录的预计日期为 "
                    f"{order_result['estimated_date'] or '待确认'}，需生产计划复核后再确认。"
                )
            else:
                reply = (
                    f"系统记录显示订单当前进度为“{order_result['stage']}”{eta}"
                    "。该信息仍需客服核实后确认。"
                )
        elif state["intent"] == "delivery":
            reply = "交期未确认，交期和到货承诺需要客服及生产计划复核，需人工确认后再回复。"
        elif state["intent"] == "spec":
            reply = "需要核实该规格资料后再回复。"
        elif (
            state["intent"] not in {"quality", "cert", "after_sales", "stock"}
            and not order_unavailable
        ):
            reply = "我先为您转交客服同事核实，确认后再回复您。"
    elif route_name == "clarify":
        if state["intent"] == "stock":
            stock_result = next(
                (item for item in state["evidence"] if item["kind"] == "stock"), None
            )
            if stock_result and stock_result.get("status") == "stale":
                reply = "这条库存数据更新时间较早，库存待核实，我先请客服同事核实最新情况。"
                route_name = "review"
                reason = "STOCK_STALE_REVIEW"
            elif stock_result and stock_result.get("status") in {"not_found", "timeout"}:
                route_name = "review"
                reply = (
                    "未查到记录：该型号和色号当前没有可用库存信息，我先请客服核实后再回复。"
                    if stock_result.get("status") == "not_found"
                    else "库存查询失败，暂时无法确认可用数量，请客服核实后再回复。"
                )
            else:
                reason_code = state.get("memory_ref", {}).get("reason")
                if reason_code == "bare_color":
                    reply = "请问这个色号对应哪款面料，您是想查库存吗？"
                elif reason_code == "ambiguous":
                    reply = "请确认本次要查询的一个型号和对应色号，以免查错。"
                elif state["entities"].get("product_id"):
                    product_id = state["entities"]["product_id"]
                    reply = f"您要查的面料型号是 {product_id}，请补充色号，我再为您核对可用库存。"
                elif state["entities"].get("color_code"):
                    color = state["entities"]["color_code"]
                    reply = f"您要查的色号是 {color}，请补充面料型号或面料名称。"
                else:
                    reply = "请补充面料型号（或面料名称）和色号，我再为您核对可用库存。"
        elif state["intent"] == "spec":
            reply = "请问您咨询的是哪款面料型号？"
        elif state["intent"] == "order":
            reply = "请补充订单号，我再为您核对订单进度。"
        else:
            reply = "为避免查错，请您补充具体的产品型号或色号。"
    elif state["intent"] == "stock":
        result = next(item for item in state["evidence"] if item["kind"] == "stock")
        used_refs = [ref for ref in state["evidence_refs"] if ref.startswith("inventory:")]
        quantity = float(result["available_quantity"])
        quantity_text = f"{quantity:g}"
        updated_at = result["updated_at"]
        try:
            updated_at = parse_time(str(updated_at)).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
        if quantity == 0:
            reply = f"暂无可用库存，可用数量为 0 米，数据更新时间为 {updated_at}。"
        else:
            reply = f"当前可用库存为 {quantity_text} 米，数据更新时间为 {updated_at}。"
    elif state["intent"] == "spec":
        reply = "需要核实该规格资料后再回复。"
        route_name = "review"
    elif state["intent"] == "quality":
        reply = "请提供同一光源下的对比照片和样布标签，方便我们复核留样与质量情况。"
    elif state["intent"] == "cert":
        reply = "认证或检测资料需要人工核对型号、目标市场、认证名称和检测项目后再确认。"
    elif state["intent"] == "after_sales":
        reply = "售后申请请准备问题描述、样布标签和现场照片，需人工核实后再整理工单草稿。"
    elif state["intent"] == "greeting":
        reply = "您好，很高兴为您服务。请问您想了解面料规格、库存还是订单进度？"
    else:
        reply = "我先请客服同事了解您的需求并协助处理。"
        route_name = "review"
    return RuleDraft(reply, route_name, used_refs, reason, guidance)
