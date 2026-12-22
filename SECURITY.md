# Security

mahlas exists to keep names, secrets and personal data from leaving your machine, so a **leak is
the most important bug** we can hear about.

## Reporting a leak or vulnerability

Report it **privately**: on GitHub, open the repository's **Security** tab → **Report a
vulnerability** ([direct link](https://github.com/Bashmaistro/mahlas/security/advisories/new)).
Please do not open a public issue for it.

Include:

- what kind of value went out (a project term, a person's name, a secret, an email, an IP, …) and
  where it was in the request (a file's content, a path, a tool call, the system prompt, …);
- a **made-up** example that shows the same pattern, never the real value or the real code
  (`"a term written as Acme Bank, with a space, went out unchanged"`);
- `mahlas --version`, `claude --version` and the output of `mahlas doctor --canary`.

`mahlas inspect last --diff` shows what a request sent next to what it was locally; it helps you
see the pattern, but do not paste its output if it contains real data.

## Türkçe

Gerçek bir ad, şifre ya da kişisel veri dışarı gittiyse **herkese açık issue açma**: repo →
**Security** → **Report a vulnerability** ile gizli bildir. Gerçek değeri değil, aynı durumu gösteren
uydurma bir örneği yaz.

## Scope

mahlas is alpha software and not a compliance certification. What it does not protect (code
structure, numbers, images, inference, …) is listed in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md);
reports about those are welcome as ideas, not as vulnerabilities.
