from typing import Any

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams

from api.ordering.tools import ToolSpec
from api.voice.tool_runner import VoiceToolRunner

# --- CONSTANTS ----------------------------------------------------------------

EMPTY_REQUIRED: list[str] = []


# --- HELPERS ------------------------------------------------------------------


# Turns one ToolSpec into a Pipecat FunctionSchema using its Pydantic argument schema.
def _function_schema(spec: ToolSpec) -> FunctionSchema:
    json_schema = spec.args_schema.model_json_schema()
    return FunctionSchema(
        name=spec.name,
        description=spec.description,
        properties=json_schema.get("properties", {}),
        required=json_schema.get("required", EMPTY_REQUIRED),
    )


# Builds the Pipecat handler of one tool; it runs the runner and gives the summary to the LLM.
def _build_handler(runner: VoiceToolRunner) -> Any:
    # Called by Pipecat each time the LLM asks for this function.
    async def handle_call(params: FunctionCallParams) -> None:
        outcome = await runner.run(params.function_name, dict(params.arguments))
        await params.result_callback(outcome.summary)

    return handle_call


# --- PUBLIC API ---------------------------------------------------------------


# The tools schema the voice LLM receives: one function per tool the runner exposes.
def build_tools_schema(runner: VoiceToolRunner) -> ToolsSchema:
    return ToolsSchema(standard_tools=[_function_schema(spec) for spec in runner.tool_specs()])


# Registers one handler per tool on the Pipecat LLM service.
def register_voice_tools(llm: Any, runner: VoiceToolRunner) -> None:
    for spec in runner.tool_specs():
        llm.register_function(spec.name, _build_handler(runner))
