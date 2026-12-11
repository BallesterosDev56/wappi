import logging
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool

from api.channels.whatsapp.option_cards import build_option_cards
from api.core.outbound_message import Link
from api.ordering.tools import LLM_TOOLS, CatalogRefs, ToolContext, ToolSpec
from api.ordering.tools.addresses import read_address_coordinates

# --- CONSTANTS ----------------------------------------------------------------

LOGGER = logging.getLogger(__name__)
STORE_TYPE = "restaurant"
DEFAULT_CURRENCY = "COP"
PROPOSAL_PENDING = "PENDING"
TOOL_ERROR_TEXT = (
    "La herramienta falló: {error}. Díselo al usuario con tus palabras o intenta otra cosa."
)


# --- MODELS -------------------------------------------------------------------


# Wraps the confirmation service so the Proposal of this turn can be read after the tool runs.
class RecordingConfirmation:
    # Keeps the real service and an empty slot for the last proposal.
    def __init__(self, confirmation: Any) -> None:
        self.confirmation = confirmation
        self.last_proposal: Any = None

    # Same call as the real service, but remembers what it answered.
    async def propose(self, **kwargs: Any) -> Any:
        self.last_proposal = await self.confirmation.propose(**kwargs)
        return self.last_proposal


# What one tool call needs to know about the turn it runs in.
@dataclass(frozen=True)
class ToolCallRuntime:
    state: dict[str, Any]
    config: RunnableConfig
    tool_call_id: str


# --- HELPERS ------------------------------------------------------------------


# Turns a failed tool into a short text the model can read, and logs the real error.
def format_tool_error(error: Exception) -> str:
    LOGGER.warning("LLM tool failed", exc_info=error)
    return TOOL_ERROR_TEXT.format(error=type(error).__name__)


# Builds the ToolContext of one tool call from the checkpointed state and the per-turn config.
def build_tool_context(
    state: dict[str, Any],
    configurable: dict[str, Any],
    recorder: RecordingConfirmation,
    deps: Any,
    coordinates: tuple[Any, Any],
) -> ToolContext:
    slots = state.get("session_slots") or {}
    user_context = state.get("user_context") or {}
    profile = user_context.get("profile") or {}
    constraints = profile.get("constraints") or {}
    address_id = slots.get("address_id")
    return ToolContext(
        gateway=configurable["gateway"],
        user_id=configurable["user_id"],
        address_id=address_id,
        lat=coordinates[0],
        lng=coordinates[1],
        store_type=STORE_TYPE,
        catalog_refs=CatalogRefs.from_dict(state.get("catalog_refs") or {}),
        allergies=list(user_context.get("allergies") or []),
        budget=slots.get("budget"),
        confirmation=recorder,
        align_picks=deps.align_picks,
        map_mood=deps.map_mood,
        taste=list(user_context.get("taste") or profile.get("taste") or []),
        dietetic_restrictions=list(constraints.get("dietetic_restrictions") or []),
        usual_items=list(profile.get("usual_items") or []),
        favorite_store_ids=[
            int(store["store_id"])
            for store in (profile.get("favorite_stores") or [])
            if store.get("store_id") is not None
        ],
    )


# Plain dict of a Proposal, so the checkpoint never holds a service object.
def proposal_to_dict(proposal: Any) -> dict[str, Any]:
    return {
        "outcome": proposal.outcome,
        "link": getattr(proposal, "link", None),
        "total": getattr(proposal, "total", None),
        "store_name": getattr(proposal, "store_name", None),
        "lines": [dict(line) for line in getattr(proposal, "lines", None) or []],
        "delivery_fee": getattr(proposal, "delivery_fee", None),
        "currency": getattr(proposal, "currency", None) or DEFAULT_CURRENCY,
    }


def _append_unique(items: list[str], value: str) -> list[str]:
    needle = value.strip().lower()
    if any(existing.strip().lower() == needle for existing in items):
        return list(items)
    return [*items, value]


def _apply_saved_preference(
    user_context: dict[str, Any] | None, saved: dict[str, str]
) -> dict[str, Any]:
    updated = dict(user_context or {})
    profile = dict(updated.get("profile") or {})
    constraints = dict(profile.get("constraints") or {})
    key, value = saved["key"], saved["value"]

    if key == "allergies":
        allergies = _append_unique(list(updated.get("allergies") or []), value)
        updated["allergies"] = allergies
        constraints["allergies"] = allergies
    elif key == "dietetic_restrictions":
        constraints["dietetic_restrictions"] = _append_unique(
            list(constraints.get("dietetic_restrictions") or []), value
        )
    elif key == "taste":
        taste = _append_unique(list(updated.get("taste") or profile.get("taste") or []), value)
        updated["taste"] = taste
        profile["taste"] = taste
    elif key in ("budget", "family_group"):
        profile[key] = value
    else:
        extras = dict(profile.get("extra") or {})
        extras[key] = _append_unique(list(extras.get(key) or []), value)
        profile["extra"] = extras

    profile["constraints"] = constraints
    profile["cold_start"] = False
    updated["profile"] = profile
    return updated


# Builds the state update of one tool call: tool message, refs, cards and the proposal if any.
def build_tool_update(
    spec: ToolSpec, runtime: ToolCallRuntime, result: Any, context: ToolContext, recorder: Any
) -> dict[str, Any]:
    outbound = list(runtime.state.get("outbound") or [])
    outbound.extend(build_option_cards(spec.name, result.data))
    update: dict[str, Any] = {
        "messages": [ToolMessage(content=result.summary, tool_call_id=runtime.tool_call_id)],
        "catalog_refs": context.catalog_refs.to_dict(),
    }
    if spec.name == "save_preference" and isinstance(result.data.get("saved"), dict):
        update["user_context"] = _apply_saved_preference(
            runtime.state.get("user_context"), result.data["saved"]
        )
    if recorder.last_proposal is not None:
        proposal = proposal_to_dict(recorder.last_proposal)
        update["proposal"] = proposal
        if proposal["link"] and proposal["outcome"] != PROPOSAL_PENDING:
            outbound.append(Link(label="Abrir enlace", url=proposal["link"]))
    update["outbound"] = outbound
    return update


# Describes each LLM tool to the model; the real work happens in ToolsNode, never in here.
def build_llm_tools(deps: Any) -> list[StructuredTool]:
    # Runs nothing: the model only needs names, descriptions and argument schemas to bind.
    async def describe_only(**arguments: Any) -> str:
        raise RuntimeError("Tools run through ToolsNode, not through the LangChain tool")

    return [
        StructuredTool.from_function(
            coroutine=describe_only,
            name=spec.name,
            description=spec.description,
            args_schema=spec.args_schema,
        )
        for spec in LLM_TOOLS.values()
    ]


# Runs the tool calls of the last AI message and returns the state update of each one.
class ToolsNode:
    # Keeps the graph deps that tool contexts need (label alignment and mood mapping).
    def __init__(self, deps: Any) -> None:
        self._deps = deps

    # Runs one tool call; a failure becomes a ToolMessage so the model can recover.
    async def _run_call(
        self, call: dict[str, Any], state: dict[str, Any], config: RunnableConfig
    ) -> dict[str, Any]:
        # 1. Unknown tool names get an error message instead of crashing the turn.
        spec = LLM_TOOLS.get(call["name"])
        if spec is None:
            return _error_update(call, ValueError(f"Unknown tool {call['name']}"))
        runtime = ToolCallRuntime(state=state, config=config, tool_call_id=call["id"])
        try:
            # 2. Validate with the spec's own schema so refs and types are checked first.
            parsed = spec.args_schema(**call["args"])
            # 3. Wrap confirmation so request_order_confirmation leaves its Proposal behind.
            recorder = RecordingConfirmation(config["configurable"]["confirmation"])
            address_id = (state.get("session_slots") or {}).get("address_id")
            coordinates = await read_address_coordinates(
                config["configurable"]["gateway"], address_id
            )
            context = build_tool_context(
                state, config["configurable"], recorder, self._deps, coordinates
            )
            result = await spec.run(context, parsed)
        except Exception as error:  # noqa: BLE001 - any tool failure must reach the model as text
            return _error_update(call, error)
        return build_tool_update(spec, runtime, result, context, recorder)

    # Entry point of the graph node: runs the pending call of the last AI message.
    async def __call__(self, state: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
        # 1. The agent node keeps one tool call per step, so the first call is the only one.
        call = state["messages"][-1].tool_calls[0]
        return await self._run_call(call, state, config)


# Builds the update of a failed call: just the error text as the tool message.
def _error_update(call: dict[str, Any], error: Exception) -> dict[str, Any]:
    message = ToolMessage(content=format_tool_error(error), tool_call_id=call["id"])
    return {"messages": [message]}
