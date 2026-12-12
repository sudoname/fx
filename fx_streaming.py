import json
def stream_events(lines):
    for line in lines:
        if not line.strip(): continue
        event=json.loads(line)
        if event.get("type") in ("PRICE","HEARTBEAT"):
            yield event
