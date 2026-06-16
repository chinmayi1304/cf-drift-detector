import json
import os
import time
import logging
from datetime import datetime, timezone

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

cfn = boto3.client("cloudformation")
sns = boto3.client("sns")
dynamodb = boto3.resource("dynamodb")
bedrock = boto3.client("bedrock-runtime", region_name=os.environ["BEDROCK_REGION"])

HISTORY_TABLE = os.environ["HISTORY_TABLE"]
ALERT_TOPIC_ARN = os.environ["ALERT_TOPIC_ARN"]
MODEL_ID = os.environ["MODEL_ID"]
STACK_NAME_FILTER = os.environ.get("STACK_NAME_FILTER", "")
SKIP_TAG_KEY = os.environ.get("SKIP_TAG_KEY", "drift-monitoring")
SKIP_TAG_VALUE = os.environ.get("SKIP_TAG_VALUE", "disabled")

# Max time to wait for DetectStackDrift to complete, per stack
MAX_POLL_SECONDS = 60
POLL_INTERVAL_SECONDS = 5


def lambda_handler(event, context):
    logger.info("Drift check started")

    stacks = list_eligible_stacks()
    logger.info("Found %d eligible stacks", len(stacks))

    drift_results = []

    for stack in stacks:
        stack_name = stack["StackName"]
        logger.info("Checking drift for stack: %s", stack_name)

        try:
            drift_status, drifted_resources = check_stack_drift(stack_name)
        except Exception as e:
            logger.error("Drift check failed for %s: %s", stack_name, str(e))
            continue

        result = {
            "stack_name": stack_name,
            "drift_status": drift_status,
            "drifted_resources": drifted_resources,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

        # Save to history regardless of drift status 
        save_to_history(result)

        if drift_status == "DRIFTED" and drifted_resources:
            logger.info("Stack %s is DRIFTED with %d resources", stack_name, len(drifted_resources))
            explanation = explain_drift(stack_name, drifted_resources)
            result["explanation"] = explanation
            drift_results.append(result)

    # Send consolidated alert if anything drifted
    if drift_results:
        send_alert(drift_results)
        logger.info("Sent alert for %d drifted stacks", len(drift_results))
    else:
        logger.info("No drift detected across all stacks")

    return {
        "statusCode": 200,
        "stacks_checked": len(stacks),
        "stacks_drifted": len(drift_results),
    }


def list_eligible_stacks() -> list[dict]:
    """
    List all active stacks, filtering out:
    - Stacks tagged drift-monitoring=disabled
    - Stacks not matching STACK_NAME_FILTER prefix (if set)
    - Nested stacks (their drift is reported via the parent)
    """
    eligible = []
    paginator = cfn.get_paginator("describe_stacks")

    for page in paginator.paginate():
        for stack in page["Stacks"]:
            name = stack["StackName"]

            # Skip nested stacks — drift on these is reported via the root stack
            if stack.get("RootId"):
                continue

            # Skip stacks in non-stable states
            if stack["StackStatus"] not in (
                "CREATE_COMPLETE", "UPDATE_COMPLETE",
                "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE",
            ):
                continue

            # Apply name filter if configured
            if STACK_NAME_FILTER:
                prefixes = [p.strip() for p in STACK_NAME_FILTER.split(",") if p.strip()]
                if prefixes and not any(name.startswith(p) for p in prefixes):
                    continue

            # Skip stacks explicitly opted out via tag
            tags = {t["Key"]: t["Value"] for t in stack.get("Tags", [])}
            if tags.get(SKIP_TAG_KEY) == SKIP_TAG_VALUE:
                logger.info("Skipping %s (tagged %s=%s)", name, SKIP_TAG_KEY, SKIP_TAG_VALUE)
                continue

            eligible.append(stack)

    return eligible


def check_stack_drift(stack_name: str) -> tuple[str, list[dict]]:
    """
    Trigger DetectStackDrift, poll until complete, return (status, drifted_resources).

    drift_status is one of: IN_SYNC, DRIFTED, NOT_CHECKED, UNKNOWN
    drifted_resources is a list of dicts with logical_id, type, and property diffs
    """
    detection = cfn.detect_stack_drift(StackName=stack_name)
    detection_id = detection["StackDriftDetectionId"]

    # Poll until detection completes
    elapsed = 0
    status = "DETECTION_IN_PROGRESS"
    while status == "DETECTION_IN_PROGRESS" and elapsed < MAX_POLL_SECONDS:
        time.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

        result = cfn.describe_stack_drift_detection_status(
            StackDriftDetectionId=detection_id
        )
        status = result["DetectionStatus"]

    if status != "DETECTION_COMPLETE":
        logger.warning("Drift detection for %s did not complete: %s", stack_name, status)
        return "UNKNOWN", []

    drift_status = result["StackDriftStatus"]  # IN_SYNC / DRIFTED / NOT_CHECKED

    if drift_status != "DRIFTED":
        return drift_status, []

    # Fetch resource-level drift details 
    drifted_resources = []
    response = cfn.describe_stack_resource_drifts(
    StackName=stack_name,
    StackResourceDriftStatusFilters=["MODIFIED", "DELETED"],
    )
    for resource in response["StackResourceDrifts"]:
            drifted_resources.append({
                "logical_id": resource["LogicalResourceId"],
                "resource_type": resource["ResourceType"],
                "drift_status": resource["StackResourceDriftStatus"],
                "property_differences": [
                    {
                        "path": d["PropertyPath"],
                        "expected": d.get("ExpectedValue", "(not set)"),
                        "actual": d.get("ActualValue", "(removed)"),
                        "change_type": d["DifferenceType"],  
                    }
                    for d in resource.get("PropertyDifferences", [])
                ],
            })

    return drift_status, drifted_resources


def explain_drift(stack_name: str, drifted_resources: list[dict]) -> dict:
    """
    Send drift details to Claude Haiku and get back a plain-English explanation.

    Returns: {"summary": str, "items": [{"resource": str, "explanation": str, "severity": str}]}
    """
    # Build a compact text representation of the drift for the prompt
    drift_text = f"Stack: {stack_name}\n\n"
    for resource in drifted_resources:
        drift_text += f"Resource: {resource['logical_id']} ({resource['resource_type']})\n"
        drift_text += f"Status: {resource['drift_status']}\n"
        for diff in resource["property_differences"]:
            drift_text += (
                f"  - {diff['path']}: "
                f"expected={diff['expected']!r}, actual={diff['actual']!r} "
                f"({diff['change_type']})\n"
            )
        drift_text += "\n"

    system_prompt = """You are a senior AWS engineer reviewing infrastructure drift reports.

For each drifted resource, explain in 1-2 plain English sentences:
1. WHAT changed (translate the technical property path into something a human understands)
2. WHY it matters (what could break, what's the risk)
3. Assign a severity: HIGH (security/availability risk), MEDIUM (config inconsistency), LOW (cosmetic/tags)

Then write a 1-sentence overall summary of the stack's drift.

Return ONLY valid JSON in this format:
{
  "summary": "one sentence overview",
  "items": [
    {"resource": "LogicalResourceId", "explanation": "2-3 sentences explaining the change, its risk, and what to do about it.", "severity": "HIGH|MEDIUM|LOW"}
  ]
}"""

    try:
        response = bedrock.invoke_model(
            modelId=MODEL_ID,
            body=json.dumps({
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": 1024,
                "system": system_prompt,
                "messages": [{"role": "user", "content": drift_text}],
                "temperature": 0,
            }),
            contentType="application/json",
            accept="application/json",
        )
        text = json.loads(response["body"].read())["content"][0]["text"].strip()

        import re
        text = re.sub(r"```(?:json)?\s*", "", text).strip("`").strip()
        return json.loads(text)

    except Exception as e:
        logger.warning("Bedrock explanation failed: %s — using fallback", e)
        return _fallback_explanation(drifted_resources)


def _fallback_explanation(drifted_resources: list[dict]) -> dict:
    """If Bedrock fails, return raw diffs so the alert is still useful."""
    items = []
    for resource in drifted_resources:
        diffs = ", ".join(
            f"{d['path']} changed from {d['expected']} to {d['actual']}"
            for d in resource["property_differences"]
        )
        items.append({
            "resource": resource["logical_id"],
            "explanation": diffs or "Resource was deleted outside CloudFormation",
            "severity": "MEDIUM",
        })
    return {
        "summary": f"{len(drifted_resources)} resource(s) drifted from their CloudFormation definition",
        "items": items,
    }


def save_to_history(result: dict):
    """Save drift check result to DynamoDB for trend analysis."""
    table = dynamodb.Table(HISTORY_TABLE)
    table.put_item(Item={
        "stackName": result["stack_name"],
        "detectedAt": result["checked_at"],
        "driftStatus": result["drift_status"],
        "driftedResourceCount": len(result["drifted_resources"]),
        "details": json.dumps(result["drifted_resources"])[:380000],  # DynamoDB item limit safety
    })


def send_alert(drift_results: list[dict]):
    """Send one consolidated SNS alert covering all drifted stacks."""
    lines = [f"CloudFormation Drift Alert — {len(drift_results)} stack(s) drifted\n"]

    for result in drift_results:
        exp = result.get("explanation", {})
        lines.append(f"\n{'='*50}")
        lines.append(f"Stack: {result['stack_name']}")
        lines.append(f"Summary: {exp.get('summary', 'N/A')}")
        lines.append("")

        for item in exp.get("items", []):
            severity_tag = f"[{item['severity']}]"
            lines.append(f"  {severity_tag} {item['resource']}")
            lines.append(f"    {item['explanation']}")
            lines.append("")

    message = "\n".join(lines)

    # Determine overall severity for the subject line
    all_severities = [
        item["severity"]
        for result in drift_results
        for item in result.get("explanation", {}).get("items", [])
    ]
    overall = "HIGH" if "HIGH" in all_severities else (
        "MEDIUM" if "MEDIUM" in all_severities else "LOW"
    )

    sns.publish(
        TopicArn=ALERT_TOPIC_ARN,
        Subject=f"[{overall}] CloudFormation drift detected in {len(drift_results)} stack(s)",
        Message=message,
    )
