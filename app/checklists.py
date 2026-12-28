"""Neutral starting points for training. A checklist never grants authority."""
from app.models import ScopeTemplate

TEMPLATES = {
    "Computers": (
        ["System and user identifiers", "Files and folders", "Account activity", "Browser activity", "Installed programs", "Attached devices", "Relevant logs and timestamps"],
        ["Targeted collection", "Forensic image", "Volatile data where authorized"],
        ["Local media only", "Exclude unrelated profiles", "Document encrypted or unavailable areas"]),
    "Cloud and provider records": (
        ["Account registration", "Access records", "Messages and attachments", "Stored files", "Account changes", "Provider metadata"],
        ["Provider production", "Authorized export"],
        ["Named accounts only", "Honor the approved date range", "No additional remote access"]),
    "External storage": (
        ["Media identifiers", "Partitions and file systems", "User files", "Metadata and timestamps", "Authorized deleted data"],
        ["Targeted collection", "Forensic image"],
        ["Submitted media only", "Document any change to the source"]),
    "IoT devices": (
        ["Identifiers and firmware", "Paired devices", "Event history", "Media and sensor data", "Configuration", "Clock and time zone"],
        ["Local export", "Device image where authorized"],
        ["Device data only", "Separate authority required for associated accounts"])
}


def additional_templates():
    for name, (categories, acquisition, restrictions) in TEMPLATES.items():
        yield ScopeTemplate(name=name, version=1, definition={
            "categories": categories, "acquisition": acquisition, "restrictions": restrictions
        })
