from functools import partial

from langgraph.graph import END, START, StateGraph

from app.agent.execution import PlannerState, attach_execution
from app.agent.query import query_business_data
from app.agent.reply import compose
from app.agent.risk import risk_check
from app.agent.routing import query_next, route
from app.agent.runtime import WorkflowRuntime
from app.agent.semantic import dispatch
from app.agent.understand import understand


def build_graph(ctx: WorkflowRuntime):
    graph = StateGraph(PlannerState)
    attach_execution(graph, ctx)
    graph.add_node("understand", partial(understand, ctx=ctx))
    graph.add_node("route", route)
    graph.add_node("query", partial(query_business_data, ctx=ctx))
    graph.add_node("risk_check", risk_check)
    graph.add_node("compose", partial(compose, ctx=ctx))
    graph.add_conditional_edges(START, dispatch, ["understand", "compile"])
    graph.add_edge("understand", "route")
    graph.add_conditional_edges("route", query_next, ["compile", "query", "risk_check"])
    graph.add_edge("query", "risk_check")
    graph.add_edge("risk_check", "compose")
    graph.add_edge("compose", END)
    return graph.compile()
