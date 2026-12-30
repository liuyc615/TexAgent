from functools import partial

from langgraph.graph import END, START, StateGraph

from app.agent.planning import plan, verify_plan
from app.agent.query import query_business_data
from app.agent.reply import compose
from app.agent.risk import risk_check
from app.agent.routing import query_next, route
from app.agent.runtime import WorkflowRuntime
from app.agent.state import WorkflowState
from app.agent.understand import understand


def build_graph(ctx: WorkflowRuntime):
    graph = StateGraph(WorkflowState)
    graph.add_node("understand", partial(understand, ctx=ctx))
    graph.add_node("route", route)
    graph.add_node("plan", partial(plan, ctx=ctx))
    graph.add_node("verify_plan", verify_plan)
    graph.add_node("query", partial(query_business_data, ctx=ctx))
    graph.add_node("risk_check", risk_check)
    graph.add_node("compose", partial(compose, ctx=ctx))
    graph.add_edge(START, "understand")
    graph.add_edge("understand", "route")
    graph.add_conditional_edges("route", query_next, ["plan", "query", "risk_check"])
    graph.add_conditional_edges(
        "plan", lambda s: "query" if s["plan_steps"] else "risk_check", ["query", "risk_check"]
    )
    graph.add_conditional_edges(
        "query",
        lambda s: "verify_plan" if s.get("plan_steps") else "risk_check",
        ["verify_plan", "risk_check"],
    )
    graph.add_edge("verify_plan", "risk_check")
    graph.add_edge("risk_check", "compose")
    graph.add_edge("compose", END)
    return graph.compile()
