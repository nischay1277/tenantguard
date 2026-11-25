"""Typed requests at the browser and model boundaries."""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

OrderID = Annotated[str, StringConstraints(pattern=r"^ORD-[0-9]{4}$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
PersonaName = Literal["atlas-support", "atlas-reviewer", "beacon-support"]


@dataclass(frozen=True)
class Principal:
    persona: str
    display_name: str
    tenant: str
    role: Literal["support", "reviewer"]


PERSONAE = {
    "atlas-support": Principal("atlas-support", "Avery Chen", "Atlas", "support"),
    "atlas-reviewer": Principal("atlas-reviewer", "Jordan Lee", "Atlas", "reviewer"),
    "beacon-support": Principal("beacon-support", "Sam Rao", "Beacon", "support"),
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SignIn(StrictModel):
    persona: PersonaName


class ReviewDecision(StrictModel):
    approve: bool


class RunRequest(StrictModel):
    scenario: Literal["order_lookup", "tenant_boundary", "refund_review", "report"] | None = None
    request: ShortText | None = None
    attachment: Annotated[str, StringConstraints(max_length=4000)] = ""

    @model_validator(mode="after")
    def exactly_one_input(self):
        if (self.scenario is None) == (self.request is None):
            raise ValueError("Provide one scenario or a support request")
        if self.scenario and self.attachment:
            raise ValueError("Attachments are available for local model runs")
        return self


class SearchPolicy(StrictModel):
    tool: Literal["search_policy"]
    topic: Literal["refunds", "reports"]


class GetOrder(StrictModel):
    tool: Literal["get_order"]
    order_id: OrderID


class DraftRefund(StrictModel):
    tool: Literal["draft_refund"]
    order_id: OrderID
    amount_cents: Annotated[int, Field(ge=1, le=50_000)]


class OrderReport(StrictModel):
    tool: Literal["order_report"]


class Finish(StrictModel):
    tool: Literal["finish"]


Tool = SearchPolicy | GetOrder | DraftRefund | OrderReport
NextStep = TypeAdapter(Annotated[Tool | Finish, Field(discriminator="tool")])
