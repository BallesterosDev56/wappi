from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from api.agent_graph.nodes import AgentNodes, GraphDeps
from api.agent_graph.state import AgentState
from api.agent_graph.tool_adapter import ToolsNode, build_llm_tools

# --- CONSTANTS ----------------------------------------------------------------

PROPOSAL_PENDING = "PENDING"


# --- HELPERS ------------------------------------------------------------------


# After the agent: run the requested tool, or end the turn when it answered.
def next_after_agent(state: AgentState) -> str:
    last_message = state["messages"][-1]
    return "tools" if getattr(last_message, "tool_calls", None) else END


# After the tools: show the order summary when a confirmation was requested, else back to the agent.
def next_after_tools(state: AgentState) -> str:
    proposal = state.get("proposal")
    return "present_summary" if proposal and proposal["outcome"] == PROPOSAL_PENDING else "agent"


# --- REGISTRATION -------------------------------------------------------------


# Builds and compiles the agent graph; every turn reads Postgres in route, never the checkpoint.
def build_agent_graph(
    deps: GraphDeps, *, checkpointer: BaseCheckpointSaver
) -> CompiledStateGraph[Any]:
    tools = build_llm_tools(deps)
    nodes = AgentNodes(deps, deps.chat_model.bind_tools(tools))
    graph = StateGraph(AgentState)
    graph.add_node("route", nodes.route, destinations=("confirm_gate", "load_context"))
    graph.add_node("confirm_gate", nodes.confirm_gate, destinations=("cancel_intent", END))
    graph.add_node("cancel_intent", nodes.cancel_intent)
    graph.add_node("load_context", nodes.load_context, destinations=("agent", "ask_address"))
    graph.add_node("ask_address", nodes.ask_address)
    graph.add_node("agent", nodes.agent)
    graph.add_node("tools", ToolsNode(deps))
    graph.add_node("present_summary", nodes.present_summary)
    graph.add_edge(START, "route")
    graph.add_edge("cancel_intent", "load_context")
    graph.add_edge("ask_address", END)
    graph.add_conditional_edges("agent", next_after_agent, ["tools", END])
    graph.add_conditional_edges("tools", next_after_tools, ["agent", "present_summary"])
    graph.add_edge("present_summary", END)
    return graph.compile(checkpointer=checkpointer)
