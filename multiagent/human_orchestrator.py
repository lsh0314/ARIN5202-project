"""Human-enabled policy for the shared LangGraph runtime."""
from .human import CriticalGateway, HumanStore
from .orchestrator import ExecutionFactory, Orchestrator
from .sandbox import ExecutionSession


class HumanOrchestrator(Orchestrator):
    human_enabled = True

    def __init__(self, client, run_log, execution_factory: ExecutionFactory = ExecutionSession, max_steps=32,
                 max_depth=3, on_event=None, human_timeout=300, adapters=None, result_contract=None, verification_policy=None, web_tools=None, roles=None, software_delivery=False):
        options = {}
        if roles is not None:
            options['roles'] = roles
        super().__init__(client, run_log, execution_factory, max_steps, max_depth, on_event,
                         result_contract, verification_policy, web_tools,
                         software_delivery=software_delivery, **options)
        self.store = HumanStore(run_log, human_timeout)
        self.gateway = CriticalGateway(self.store, adapters)
