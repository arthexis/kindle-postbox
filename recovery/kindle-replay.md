# Offline Kindle recovery

Build group-kindle-replay.py with the Box offline release tool. Supply
opaque SHA-256 entry IDs and trusted offline binary streams for the inbox.
The inbox digest covers sorted ID and content digest pairs in compact JSON.
Compare capture and restore under a held reservation with independently
authenticated producer receipt and inbox pins. Require no unfinished imports
and exactly one disposition per delivery. Restore registry, Tome state and
trigger configuration before releasing the reservation. No device writes
or service activation occur in this profile.
