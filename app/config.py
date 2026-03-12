import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    API_TITLE: str = "Beam Nesting Service"
    API_VERSION: str = "1.0.0"
    API_DESCRIPTION: str = "1D bin-packing nesting service for structural steel beams"

    OUTPUT_DIR: str = "/app/outputs"
    RESULTS_DIR: str = "/app/outputs/results"

    # Max concurrent CP-SAT solves running simultaneously.
    # Each job uses cpu_count // MAX_CONCURRENT_JOBS search workers.
    MAX_CONCURRENT_JOBS: int = 2

    @property
    def workers_per_job(self) -> int:
        cpu = os.cpu_count() or 2
        return max(1, cpu // self.MAX_CONCURRENT_JOBS)

    model_config = {"env_prefix": "NESTING_"}


settings = Settings()
