"""Human-enabled policy for the shared LangGraph runtime."""
from .chat import ROLES
from .human import CriticalGateway, HumanStore
from .orchestrator import Orchestrator
from .sandbox import ExecutionSession


class HumanOrchestrator(Orchestrator):
    human_enabled = True

    def __init__(self, client, run_log, execution_factory=ExecutionSession, max_steps=32,
                 max_depth=3, on_event=None, human_timeout=300, adapters=None, result_contract=None, verification_policy=None, web_tools=None, roles=ROLES, team=None, max_seconds=None):
        super().__init__(client, run_log, execution_factory, max_steps, max_depth, on_event, result_contract, verification_policy, web_tools, roles, team, max_seconds)
        self.store = HumanStore(run_log, human_timeout)
        self.gateway = CriticalGateway(self.store, adapters)
