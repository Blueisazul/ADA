from dataclasses import dataclass


@dataclass(frozen=True)
class RegressionResult:
    name: str
    expected: str
    actual: str

    @property
    def passed(self) -> bool:
        return self.expected == self.actual
