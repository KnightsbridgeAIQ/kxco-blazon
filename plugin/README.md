# Blazon for Claude Code

Lets Claude draw banners, blog covers, social posts, ads and cards from a
plain-language request, for example: "Make an Instagram post announcing our Friday
opening, dark blue and gold."

Claude writes a description of the picture, and the `kxco-blazon` Python package draws
it on your machine and reports layout problems back. No image model or API key is
involved. It does not make photographs or realistic scenes.

```
/plugin install blazon --marketplace KnightsbridgeAIQ/kxco-blazon
```

Needs Python 3.10 or later. Claude installs `kxco-blazon` from PyPI on first use, or you
can run `pip install kxco-blazon` yourself. The plugin contains one skill and no hooks,
servers or background processes.
