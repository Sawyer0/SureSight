"""Policy checks for the production ALB and WAF ingress template."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast

import yaml


class CloudFormationLoader(yaml.SafeLoader):
    """Load CloudFormation YAML tags into inspectable intrinsic-function values."""


def _construct_intrinsic(loader: CloudFormationLoader, tag_suffix: str, node: yaml.Node) -> Any:
    tag = tag_suffix.lstrip("!")
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node)
    else:
        raise TypeError("Unsupported CloudFormation YAML node")
    return {f"Fn::{tag}" if tag not in {"Ref", "Condition"} else tag: value}


cast(Any, CloudFormationLoader).add_multi_constructor("!", _construct_intrinsic)

TEMPLATE_PATH = Path(__file__).parents[1] / "infra" / "production-ingress.yml"
Template = dict[str, Any]
EXCLUDED_CALLBACKS = {
    "/webhooks/ring",
    "/alexa",
    "/alexa/smart-home",
}


def _load_template() -> Template:
    with TEMPLATE_PATH.open(encoding="utf-8") as template_file:
        return cast(Template, yaml.load(template_file, Loader=CloudFormationLoader))


def _rate_scope_down_statement(template: Template) -> Any:
    rule = template["Resources"]["IngressWebAcl"]["Properties"]["Rules"][0]
    return rule["Statement"]["RateBasedStatement"]["ScopeDownStatement"]


def _matches_exclusion(template: Template, method: str, path: str) -> bool:
    statements = _rate_scope_down_statement(template)["NotStatement"]["Statement"]["AndStatement"][
        "Statements"
    ]
    excluded_method = statements[0]["ByteMatchStatement"]["SearchString"]
    excluded_paths = {
        statement["ByteMatchStatement"]["SearchString"]
        for statement in statements[1]["OrStatement"]["Statements"]
    }
    return method == excluded_method and path in excluded_paths


def test_rate_rule_matches_ordinary_paths_and_excludes_only_callbacks() -> None:
    template = _load_template()
    rule = template["Resources"]["IngressWebAcl"]["Properties"]["Rules"][0]
    scope_down = _rate_scope_down_statement(template)
    assert rule["Statement"]["RateBasedStatement"]["AggregateKeyType"] == "IP"
    assert "Ref" in rule["Statement"]["RateBasedStatement"]["Limit"]
    assert (
        scope_down["NotStatement"]["Statement"]["AndStatement"]["Statements"][0][
            "ByteMatchStatement"
        ]["SearchString"]
        == "POST"
    )
    assert (
        template["Resources"]["IngressWebAcl"]["Properties"]["VisibilityConfig"][
            "CloudWatchMetricsEnabled"
        ]
        is True
    )
    assert "RateLimitMetricName" in template["Outputs"]
    assert "AllowedRequestsMetricName" in template["Outputs"]

    uri_paths = {
        statement["ByteMatchStatement"]["SearchString"]
        for statement in scope_down["NotStatement"]["Statement"]["AndStatement"]["Statements"][1][
            "OrStatement"
        ]["Statements"]
    }
    assert uri_paths == EXCLUDED_CALLBACKS
    assert not _matches_exclusion(template, "GET", "/alexa")
    assert not _matches_exclusion(template, "POST", "/alexa/child")
    assert not _matches_exclusion(template, "GET", "/dashboard")
    assert _matches_exclusion(template, "POST", "/webhooks/ring")
    assert _matches_exclusion(template, "POST", "/alexa")
    assert _matches_exclusion(template, "POST", "/alexa/smart-home")
    assert "Fn::If" in rule["Action"]


def test_callback_paths_still_route_to_api_and_app_authentication_remains_present() -> None:
    template = _load_template()
    patterns = [
        path
        for name, parameter in template["Parameters"].items()
        if name.startswith("ApiPathPatterns")
        for path in parameter["Default"].split(",")
    ]
    assert all(
        any(fnmatchcase(path, pattern) for pattern in patterns) for path in EXCLUDED_CALLBACKS
    )
    assert {
        "/auth/*",
        "/homes/*",
        "/v1/*",
        "/account",
        "/chat",
        "/confirm/*",
        "/home/status",
        "/link",
        "/push/subscriptions",
        "/ring/token-exchange",
        "/sms/inbound",
        "/webhooks/*",
    } <= set(patterns)
    listener_rules = [
        resource
        for resource in template["Resources"].values()
        if resource["Type"] == "AWS::ElasticLoadBalancingV2::ListenerRule"
    ]
    assert len(listener_rules) == 6
    for rule in listener_rules:
        path_patterns = template["Parameters"][
            rule["Properties"]["Conditions"][0]["PathPatternConfig"]["Values"]["Ref"]
        ]["Default"].split(",")
        assert len(path_patterns) <= 3
        assert sum(pattern.count("*") + pattern.count("?") for pattern in path_patterns) <= 5

    source_root = Path(__file__).parents[1] / "services" / "api" / "routes"
    assert "verify_ring_signature" in (source_root / "ring_webhooks.py").read_text()
    assert "_verify_request" in (source_root / "alexa.py").read_text()
    assert "verify_bridge_authentication" in (source_root / "alexa_smart_home.py").read_text()


def test_target_groups_are_health_checked_and_required_inputs_have_no_defaults() -> None:
    template = _load_template()
    resources = template["Resources"]
    for target_group in ("WebTargetGroup", "ApiTargetGroup"):
        properties = resources[target_group]["Properties"]
        assert properties["HealthCheckEnabled"] is True
        assert properties["HealthCheckPath"]["Ref"]
        assert properties["Targets"]
    required_parameters = (
        "CertificateArn",
        "WebTargetIp",
        "WebTargetPort",
        "ApiTargetIp",
        "ApiTargetPort",
        "RateLimitRequests",
    )
    for parameter in required_parameters:
        assert "Default" not in template["Parameters"][parameter]
    assert template["Parameters"]["RateRuleAction"]["Default"] == "COUNT"
    assert template["Parameters"]["RateRuleAction"]["AllowedValues"] == ["COUNT", "BLOCK"]
