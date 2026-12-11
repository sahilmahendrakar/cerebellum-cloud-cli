# Cerebellum Cloud

Deploy your own fine-tuned or custom model on [Cerebellum Cloud](https://www.cerebellumlabs.ai/), test it, and call
it with any OpenAI SDK, without leaving Claude.

Cerebellum Cloud hosts models whose weights you own (full fine-tunes, LoRA adapters and GGUF files) behind an
OpenAI-compatible API, priced per token. It is not for another provider's stock models.

## Install

In Claude Code:

```
/plugin install cerebellum-cloud --marketplace sahilmahendrakar/cerebellum-cloud-cli
```

## What the plugin adds

One skill, `cerebellum-cloud`. It tells Claude when and how to use the `c2` command-line tool to:

- deploy a model from a Hugging Face repo, a storage bucket path or download links
- wait until the model is ready and send it a test request
- write the endpoint and a new key into your project's `.env` file without printing the key
- show your models, their usage and what they have cost

The plugin is instructions only. It has no hooks, no MCP server and no code of its own.

## What runs, and where data goes

- The skill asks Claude to run `c2`. Install it yourself with `pipx install cerebellum-cloud` or
  `uv tool install cerebellum-cloud`. If it isn't installed, Claude may ask to run it with `uvx cerebellum-cloud`,
  which downloads the package from PyPI. The source is at
  [github.com/sahilmahendrakar/cerebellum-cloud-cli](https://github.com/sahilmahendrakar/cerebellum-cloud-cli).
- `c2` calls the Cerebellum Cloud API at `api.cerebellumlabs.ai` to deploy and call your models. It contacts no
  other service itself.
- For a model in a storage bucket, `c2` runs the cloud command-line tool you are already signed in to, on your
  machine, to make read-only download links that it passes to Cerebellum Cloud. It never reads, prints or stores a
  credential.
- Sign-in is a link that you open and approve in your browser. Claude never approves it. `c2` saves the sign-in
  token on your own machine.
- Adding credits and connecting Hugging Face stay with you.

## Links

- [Docs](https://www.cerebellumlabs.ai/cloud/docs/agents/)
- [Support](https://github.com/sahilmahendrakar/cerebellum-cloud-cli/issues)
- [Privacy policy](https://www.cerebellumlabs.ai/cloud/privacy/)
- [Terms](https://www.cerebellumlabs.ai/cloud/terms/)
