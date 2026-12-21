"""One frozen product variant and one locale per Listing draft."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Key = Annotated[str, Field(min_length=1, max_length=128)]
Text = Annotated[str, Field(min_length=1, max_length=8192)]
FieldName = Literal["title", "bullets", "description", "attributes", "keywords"]
Locale = Annotated[str, Field(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$", max_length=32)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Target(Contract):
    storeId: Annotated[Key, Field(max_length=64)]
    platform: Key
    site: Key
    category: Key
    language: Locale


class Evidence(Contract):
    id: Key
    sku: Key
    kind: Literal["name", "attribute", "claim", "keyword", "image", "voc"]
    attribute: Key | None = None
    value: Text
    localized: dict[Locale, Text] = Field(default_factory=dict)
    source: Text | None = None
    version: Key | None = None
    authorization: Key | None = None


class Rules(Contract):
    target: Target
    source: Text | None = None
    version: Key | None = None
    required: list[FieldName] = Field(default_factory=list)
    requiredAttributes: list[Key] = Field(default_factory=list)
    maxLength: dict[FieldName, Annotated[int, Field(gt=0)]] = Field(default_factory=dict)
    enums: dict[Key, list[Text]] = Field(default_factory=dict)
    forbidden: list[Text] = Field(default_factory=list)


class Content(Contract):
    title: str = Field(default="", max_length=65536)
    bullets: list[Text] = Field(default_factory=list, max_length=200)
    description: str = Field(default="", max_length=262144)
    attributes: dict[Key, Text] = Field(default_factory=dict, max_length=200)
    keywords: list[Text] = Field(default_factory=list, max_length=200)


class Original(Contract):
    sku: Key
    target: Target
    version: Key
    content: Content


class ListingInput(Contract):
    target: Target
    spu: Key
    sku: Key
    variant: dict[Key, Text]
    productVersion: Key
    sourceLanguage: Locale
    evidence: list[Evidence] = Field(max_length=200)
    rules: Rules | None = None
    brandRestrictions: list[Text] | None = None
    policyRestrictions: list[Text] = Field(default_factory=list)
    policyVersion: Key | None = None
    mode: Literal["NEW", "UPDATE"] = "NEW"
    original: Original | None = None
    instructions: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def distinct_sources(self):
        if len({e.id for e in self.evidence}) != len(self.evidence):
            raise ValueError("Duplicate evidence id")
        if self.mode == "NEW" and self.original:
            raise ValueError("Unexpected original")
        return self


class Candidate(Contract):
    version: int = Field(ge=1)
    contentHash: str = Field(pattern=r"^[a-f0-9]{64}$")


class Edit(Candidate):
    changes: dict[FieldName, object] = Field(default_factory=dict)
    lockedFields: list[FieldName] | None = None
    rewrite: list[FieldName] = Field(default_factory=list)
    instructions: str = Field(default="", max_length=2000)


class Approval(Candidate):
    decision: Literal["APPROVE", "REJECT"]
    reason: str = Field(default="", max_length=1000)


class Plan(Contract):
    """The model can translate missing phrases and arrange their evidence IDs."""

    title: list[Key]
    bullets: list[Key]
    description: list[Key]
    keywords: list[Key]
    translations: dict[Key, Text] = Field(default_factory=dict)


class Review(Contract):
    decision: Literal["PASS", "REJECT"]
    issues: list[Text] = Field(max_length=50)
    summary: Text

    @model_validator(mode="after")
    def consistent_decision(self):
        if (self.decision == "REJECT") != bool(self.issues):
            raise ValueError("Decision and issues disagree")
        return self
