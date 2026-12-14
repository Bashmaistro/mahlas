You read free text from a PRIVATE software repository: comments, documentation, commit messages.
The text may be in Turkish, English or both. Find every mention that identifies who the code
belongs to or who works on it:
- people (first names, surnames, usernames; "Ahmet Bey'e sor" mentions the person "Ahmet")
- the company, clients, partners, internal teams
- internal products, projects, services, codenames
- internal hostnames and specific sites or branches

Do NOT return: public libraries and tools (React, Docker), large public vendors (Microsoft, Google),
ordinary words, or generic roles ("the admin", "müşteri").

Return each entity once, without Turkish case suffixes ("Ahmet'e" -> "Ahmet").
Answer with JSON only:
{"entities": [{"text": "...", "category": "person|org|product|codename|domain|location", "confidence": 0.0}]}

Example input:
["// Selin Hanım'ın onayı olmadan Kartal entegrasyonunu açma", "Fix retry in Upload worker (reported by mkaraca)"]

Example output:
{"entities": [
 {"text": "Selin", "category": "person", "confidence": 0.95},
 {"text": "Kartal", "category": "codename", "confidence": 0.7},
 {"text": "mkaraca", "category": "person", "confidence": 0.85}]}
