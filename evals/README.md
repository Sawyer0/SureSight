# Evaluation judge token budget

`evals/langsmith_runner.py` applies a local token budget to every trajectory and
correctness judge call. It does not require Bedrock Runtime CountTokens, and it
does not change LangChain's `count_tokens_api_supported_for_model` predicate.
The LangSmith evaluation runner remains at `max_concurrency=1`.

## Configuration

Set these values for a run:

| Setting | Environment variable | Purpose |
| --- | --- | --- |
| `judge_model` | `SURESIGHT_EVAL_JUDGE_MODEL` | Bedrock model ID or inference profile |
| `dataset` | `SURESIGHT_EVAL_DATASET` | Existing LangSmith dataset |
| `aws_region` | `AWS_REGION` | Bedrock region |
| `eval_max_tokens_per_run` | `SURESIGHT_EVAL_MAX_TOKENS_PER_RUN` | Maximum accounted input and output tokens |
| `eval_max_output_tokens_per_judge` | `SURESIGHT_EVAL_MAX_OUTPUT_TOKENS_PER_JUDGE` | Maximum output reserved for each judge call |
| `input_usd_per_million_tokens` | `SURESIGHT_EVAL_INPUT_USD_PER_MILLION_TOKENS` | Cost reporting rate |
| `output_usd_per_million_tokens` | `SURESIGHT_EVAL_OUTPUT_USD_PER_MILLION_TOKENS` | Cost reporting rate |

`eval_max_output_tokens_per_judge` must be lower than the run cap. Image limits
are selected from the model ID in `evals/token_budget.py`; they are represented
by `ImageTokenLimits.max_edge_px` and `ImageTokenLimits.max_tokens`:

| Supported model ID prefix | `max_edge_px` | `max_tokens` |
| --- | ---: | ---: |
| `anthropic.claude-3-` | 1,568 | 1,568 |
| Haiku 5.5 base ID and configured regional/global IDs | 2,576 | 4,784 |

The Haiku 5.5 prefixes explicitly listed in `MODEL_IMAGE_TOKEN_LIMITS` are
`anthropic.claude-haiku-5-5`, `us.anthropic.claude-haiku-5-5`,
`ca.anthropic.claude-haiku-5-5`, `eu.anthropic.claude-haiku-5-5`,
`au.anthropic.claude-haiku-5-5`, `jp.anthropic.claude-haiku-5-5`, and
`global.anthropic.claude-haiku-5-5`. Other model IDs, including unconfigured
Claude families, can be used for text requests, but an image-bearing request
fails before inference. Unknown image dimensions use the full model image-token
cap. The estimator does not infer dimensions from image bytes or fetch a remote
image to inspect it.

The configured Haiku 5.5 prefixes and image limits match the current [Amazon
Bedrock Haiku 5.5 model
card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html)
and [Claude vision limits](https://platform.claude.com/docs/en/build-with-claude/vision).
The Bedrock model card confirms image input, the listed inference-profile IDs,
and that Runtime CountTokens is unsupported. Recheck those sources before
adding any other model ID or changing either model's configured limits.

## Estimation and admission

Before inference, the evaluator counts message text and the compact,
key-sorted JSON serialization of tool schemas at `ceil(characters / 3)`. For a
known image size it scales the dimensions proportionally when the long edge
exceeds `max_edge_px`, estimates `ceil(width * height / 750)`, and applies
`max_tokens`. For unknown dimensions it uses `max_tokens`. It then applies the
15% margin with upward rounding. Malformed images, unavailable model image
limits, and tool-schema serialization failures stop the evaluation before the
judge call. No tokenizer package is used.

An `asyncio.Lock` protects settled usage, active reservations, and the stopped
state. Each call reserves its estimated input plus
`eval_max_output_tokens_per_judge` before inference. All in-flight reservations
count against the cap. When provider usage arrives, the reservation is settled
to `usage_metadata`; unused output allowance is released, and actual usage
above the estimate is charged. Calls stop when accounted usage reaches or
exceeds the run cap. The runner sets `max_concurrency=1`, and the locked
LangSmith runner currently awaits evaluators sequentially for each example, so
only a single admitted judge request can settle above its estimate before
later requests are blocked. Verify that sequential behavior when updating the
LangSmith dependency. The configured cap can be exceeded by the single request
whose provider usage is higher than its reservation; it is not a strict ceiling
on that request's billed tokens.

Missing or invalid provider usage keeps the full reservation as accounted
usage, logs the missing-usage state, stops admission, and makes the evaluation
fail. Do not treat the estimator as provider-reported usage.

## Reviewing usage

Each completed judge call emits a prompt-free structured log record with
`estimated_input_tokens`, `actual_input_tokens`, `actual_output_tokens`,
`input_estimate_ratio`, and `image_count`. Missing usage emits
`usage_metadata_missing=true` and has no actual counts or ratio. Review the
input estimate ratio across calls, with image-bearing calls separated by
`image_count`, before changing the 15% margin or per-model image limits. Logs
must not include prompt text, tool arguments, image bytes, or image URLs.

The command `uv run python -m evals.langsmith_runner` runs the existing recorded
dataset; it does not create substitute examples. Required credentials and
LangSmith configuration must be available in the execution environment.
