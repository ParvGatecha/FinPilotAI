"""CLI entrypoint for running the FinPilot AI Tally Windows agent."""

from tally_agent.agent import TallyAgentRunner
from tally_agent.cloud_client import FinPilotCloudClient
from tally_agent.config import AgentSettings
from tally_agent.tally_client import LocalTallyClient


def main() -> None:
    settings = AgentSettings()  # type: ignore[call-arg]
    cloud_client = FinPilotCloudClient(settings=settings)
    tally_client = LocalTallyClient(
        base_url=settings.tally_base_url,
        timeout_seconds=settings.tally_timeout_seconds,
        max_retries=settings.tally_max_retries,
        backoff_seconds=settings.tally_retry_backoff_seconds,
    )
    runner = TallyAgentRunner(
        settings=settings,
        cloud_client=cloud_client,
        tally_client=tally_client,
    )
    runner.run_forever()


if __name__ == "__main__":
    main()
