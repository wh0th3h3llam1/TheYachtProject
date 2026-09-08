TEMPLATE_EXPLANATIONS = {
    "smoke": "Camera '{camera}' shows a moving region brighter and greyer than normal, consistent with smoke or vapour ({pct}% confidence, {sev}).",
    "fire": "Camera '{camera}' shows flickering flame-coloured pixels, consistent with open flame ({pct}% confidence, {sev}).",
    "leak": "Camera '{camera}' shows a dark, colourless patch spreading on the floor, consistent with a fluid leak ({pct}% confidence, {sev}).",
    "overheating": "Thermal camera '{camera}' shows a growing hot spot, consistent with overheating ({pct}% confidence, {sev}).",
    "abnormal_motion": "Camera '{camera}' detected movement in an area that is normally still ({pct}% confidence, {sev}).",
    "person": "Camera '{camera}' detected a person in the monitored zone ({pct}% confidence, {sev}).",
}

TEMPLATE_ACTIONS = {
    "smoke": ["Send a crew member to visually check the space", "Locate the source: generator, engine, electrical panel", "Prepare portable extinguisher and be ready to shut down ventilation"],
    "fire": ["Raise the fire alarm and alert all crew", "Shut down engines, fuel supply and ventilation to the space", "Fight the fire only if it is small and you have a clear escape route"],
    "leak": ["Inspect hoses, fittings and seals near the patch", "Identify the fluid (fuel, oil, coolant, water)", "Isolate the source and contain the spill with absorbent pads"],
    "overheating": ["Reduce engine load", "Check coolant flow, raw-water intake and strainer", "Confirm temperature on the engine gauges"],
    "abnormal_motion": ["Review the live feed", "Check for loose equipment or vibration", "Confirm whether crew are working in the space"],
    "person": ["Verify the person is authorised crew", "If not, alert the captain and secure access points", "Keep the camera on the person and log the time"],
}

def _template(anomaly_type, severity, confidence, camera_id, procedure) -> dict:
    explanation = TEMPLATE_EXPLANATIONS.get(
        anomaly_type, "Camera '{camera}' raised an unclassified anomaly ({pct}% confidence, {sev})."
    ).format(camera=camera_id, pct=round(confidence * 100, 1), sev=severity.upper())
    actions = (procedure or {}).get("immediate_actions") or TEMPLATE_ACTIONS.get(
        anomaly_type, ["Inspect the area and confirm what the camera shows"]
    )
    if procedure:
        explanation += " Recommended steps follow the crew safety procedure on file."
    return {"verdict": None, "explanation": explanation, "recommended_actions": list(actions)[:5]}


def format_actions(actions) -> str:
    return "\n".join(f"{i}. {a.strip()}" for i, a in enumerate(actions, 1) if a and a.strip())


