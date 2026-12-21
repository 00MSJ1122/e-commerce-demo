"""ADS_OPERATIONS / LISTING_DRAFT. Only the server resolves text from scoped evidence."""

import re
import unicodedata

from commerce_hub.contracts.listing import Content, ListingInput, Plan
from commerce_hub.foundation.errors import HubError


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def quantities(text):
    # Localization may change wording, never convert or drop measurements.
    return re.findall(
        r"\d+(?:[.,]\d+)?\s*(?:mm|cm|km|kg|mg|ml|lb[s]?|oz|ft|inch(?:es)?|in|m|g|l|w|v|%|°c|°f|厘米|毫米|克|千克|米)?",
        normalized(text),
    )


def difference(before, after):
    return {k: {"old": before.get(k), "new": value} for k, value in after.items() if before.get(k) != value}


class ListingGenerator:
    def __init__(self, data: ListingInput, translations=None):
        self.data = data
        self.rules = data.rules if data.rules and data.rules.target == data.target else None
        self.issues = []
        self.parts = {}
        self.translations = translations or {}
        self.untranslated = {}
        self.evidence = {item.id: item for item in data.evidence}
        self.images = []
        self._preflight()

    def issue(self, field, code, detail=""):
        self.issues.append({"field": field, "code": code, "detail": detail})

    def _preflight(self):
        data = self.data
        if not self.rules or not self.rules.source or not self.rules.version:
            self.issue("rules", "RULES_UNVERIFIED", "目标站点、语言和类目规则待人工核验")
        if data.brandRestrictions is None:
            self.issue("brandRestrictions", "BRAND_RULES_MISSING")
        if data.policyRestrictions and not data.policyVersion:
            self.issue("policyVersion", "POLICY_UNVERIFIED")
        if data.mode == "UPDATE" and (
            not data.original
            or data.original.target != data.target
            or data.original.sku != data.sku
            or not any(data.original.content.model_dump().values())
        ):
            self.issue("original", "SOURCE_VERSION_REQUIRED")
        seen = set()
        for item in data.evidence:
            path = "evidence." + item.id
            if item.sku != data.sku:
                self.issue(path, "WRONG_SKU")
                continue
            if item.kind == "voc":
                continue
            if not item.source or not item.version:
                self.issue(path, "PROOF_MISSING")
                continue
            if item.kind in ("image", "claim") and not item.authorization:
                self.issue(path, "AUTHORIZATION_MISSING")
                continue
            if item.kind == "image":
                self.images.append(item.id)
                continue
            if item.kind == "attribute":
                if not item.attribute or data.variant.get(item.attribute, item.value) != item.value:
                    self.issue(path, "VARIANT_MISMATCH")
                    continue
            if item.kind in ("name", "attribute"):
                key = item.attribute if item.kind == "attribute" else None
                if key in seen:
                    self.issue(path, "FACT_CONFLICT")
                    continue
                seen.add(key)
            lang = data.target.language
            value = item.value if lang == data.sourceLanguage else item.localized.get(lang)
            if not value:
                value = self.translations.get(item.id)
            if not value:
                self.untranslated[item.id] = {
                    "kind": item.kind,
                    "attribute": item.attribute,
                    "text": item.value,
                }
                self.issue(path, "LOCALIZATION_REQUIRED", lang)
                continue
            if [x.replace(" ", "") for x in quantities(value)] != [
                x.replace(" ", "") for x in quantities(item.value)
            ]:
                self.issue(path, "NUMBER_OR_UNIT_CHANGED")
                continue
            language = lang.split("-")[0]
            if (
                language in {"en", "fr", "es", "de", "it", "pt"}
                and re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", value)
            ) or (
                language == "zh"
                and item.kind in {"name", "claim"}
                and not re.search(r"[\u3400-\u9fff]", value)
            ):
                self.issue(path, "LANGUAGE_MISMATCH", lang)
                continue
            self.parts[item.id] = {"kind": item.kind, "attribute": item.attribute, "text": value}
        if not self.images:
            self.issue("images", "AUTHORIZED_IMAGE_REQUIRED")
        if not self.ids("name"):
            self.issue("title", "NAME_REQUIRED")
        attributes = {p["attribute"] for p in self.parts.values() if p["kind"] == "attribute"}
        required = set(data.variant)
        if self.rules:
            required.update(self.rules.requiredAttributes)
        for key in sorted(required - attributes):
            self.issue("attributes." + key, "REQUIRED")
        if not attributes:
            self.issue("attributes", "SPECIFICATION_REQUIRED")

    def ids(self, kind):
        return [k for k, part in self.parts.items() if part["kind"] == kind]

    def replay(self):
        names, attrs, claims = self.ids("name"), self.ids("attribute"), self.ids("claim")
        return Plan(
            title=names + attrs,
            bullets=claims or attrs,
            description=names + claims + attrs,
            keywords=self.ids("keyword"),
        )

    def render(self, plan):
        def resolve(keys, keyword=False):
            if len(set(keys)) != len(keys) or any(
                k not in self.parts or (self.parts[k]["kind"] == "keyword") != keyword for k in keys
            ):
                raise HubError("LISTING_INVALID_CITATION", 409)
            return [self.parts[k]["text"] for k in keys]

        end = "。" if self.data.target.language.split("-")[0] in {"zh", "ja"} else ". "
        sentences = resolve(plan.description)
        return Content(
            title=" · ".join(resolve(plan.title)),
            bullets=resolve(plan.bullets),
            description="".join(
                s + (" " if s.endswith((".", "。", "!", "！")) else end) for s in sentences
            ).strip(),
            attributes={p["attribute"]: p["text"] for p in self.parts.values() if p["kind"] == "attribute"},
            keywords=resolve(plan.keywords, True),
        )

    def validate(self, content: Content):
        issues = self.issues.copy()
        claims = []
        fields = content.model_dump()
        rules = self.rules
        forbidden = (self.data.brandRestrictions or []) + self.data.policyRestrictions
        if rules:
            forbidden += rules.forbidden
        required = {"title", *(rules.required if rules else [])}
        for key in sorted(required):
            if not fields[key]:
                issues.append({"field": key, "code": "REQUIRED"})
        for key in self.data.variant.keys() | set(rules.requiredAttributes if rules else []):
            if key not in content.attributes:
                issues.append({"field": "attributes." + key, "code": "REQUIRED"})
        for field, value in fields.items():
            items = (
                value.items()
                if isinstance(value, dict)
                else enumerate(value)
                if isinstance(value, list)
                else [(None, value)]
            )
            for index, text in items:
                path = field if index is None else f"{field}.{index}"
                if not text:
                    continue
                if rules and (limit := rules.maxLength.get(field)) and len(text) > limit:
                    issues.append({"field": path, "code": "MAX_LENGTH", "limit": limit})
                if (
                    field == "attributes"
                    and rules
                    and index in rules.enums
                    and text not in rules.enums[index]
                ):
                    issues.append({"field": path, "code": "ENUM", "allowed": rules.enums[index]})
                for term in forbidden:
                    if normalized(term) in normalized(text):
                        issues.append({"field": path, "code": "FORBIDDEN", "detail": term})
                # Attribute and keyword values must match entirely. Text fields can
                # concatenate exact authorized phrases separated by punctuation.
                eligible = [
                    k
                    for k, part in self.parts.items()
                    if (field == "keywords") == (part["kind"] == "keyword")
                    and (
                        field != "attributes" or (part["kind"] == "attribute" and part["attribute"] == index)
                    )
                ]
                eligible.sort(key=lambda k: -len(self.parts[k]["text"]))
                remaining = text
                cited = set()
                while remaining:
                    match = next((k for k in eligible if remaining.startswith(self.parts[k]["text"])), None)
                    if not match or match in cited:
                        issues.append({"field": path, "code": "UNSUPPORTED_CLAIM"})
                        break
                    cited.add(match)
                    phrase = self.parts[match]["text"]
                    tail = remaining[len(phrase) :]
                    if tail and (field in ("keywords", "attributes") or tail[0] not in " ·，,。.!！、\n"):
                        issues.append({"field": path, "code": "UNSUPPORTED_CLAIM"})
                        break
                    proof = self.evidence[match]
                    claims.append(
                        {
                            "field": path,
                            "claim": phrase,
                            "original": proof.value,
                            "modelTranslated": match in self.translations,
                            "evidenceId": match,
                            "version": proof.version,
                            "source": proof.source,
                            "sku": proof.sku,
                            "authorization": proof.authorization,
                        }
                    )
                    remaining = tail.lstrip(" ·，,。.!！、\n")
        if not any(c["field"] == "title" and c["evidenceId"] in self.ids("name") for c in claims):
            issues.append({"field": "title", "code": "NAME_REQUIRED"})
        missing = [key for key in ("material", "size") if key not in content.attributes]
        if not self.ids("keyword"):
            missing.append("keywords")
        return {
            "issues": issues,
            "missing": missing,
            "claimEvidenceMap": claims,
            "imageEvidenceIds": self.images,
            "translations": self.translations,
            "rulesVersion": rules.version if rules else None,
            "language": self.data.target.language,
            "category": self.data.target.category,
            "valid": not issues,
        }
