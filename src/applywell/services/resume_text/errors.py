from applywell.schemas.resumes import ResumeProblem


class ResumeTextError(Exception):
    def __init__(self, problem: ResumeProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class ResumeReaderError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"The resume reader failed: {reason}")
