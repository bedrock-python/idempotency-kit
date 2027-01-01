# Changelog

## [0.7.1](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.7.0...idempotency-kit-v0.7.1) (2027-01-01)


### Bug Fixes

* refuse a commit inside the action of the PostgreSQL coordinator ([#91](https://github.com/bedrock-python/idempotency-kit/issues/91)) ([60e180b](https://github.com/bedrock-python/idempotency-kit/commit/60e180b5031cbf125032b513be9bc317b97d1558))

## [0.7.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.6.0...idempotency-kit-v0.7.0) (2027-01-01)


### Features

* keep the idempotency record in the caller's PostgreSQL transaction ([#89](https://github.com/bedrock-python/idempotency-kit/issues/89)) ([7b07873](https://github.com/bedrock-python/idempotency-kit/commit/7b078736dca7b9adf3de1b6fe975ecf07c44ba41))

## [0.6.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.5.2...idempotency-kit-v0.6.0) (2026-12-29)


### Features

* support Python 3.15 ([#87](https://github.com/bedrock-python/idempotency-kit/issues/87)) ([70314c3](https://github.com/bedrock-python/idempotency-kit/commit/70314c38a204c971ce079270f84379d1094172b9))

## [0.5.2](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.5.1...idempotency-kit-v0.5.2) (2026-12-24)


### Bug Fixes

* **deps:** replace orjson with the patched fork meteorjson ([#84](https://github.com/bedrock-python/idempotency-kit/issues/84)) ([8580fc6](https://github.com/bedrock-python/idempotency-kit/commit/8580fc68baf7fe78ddf164bd5590a5a1162c83f5))

## [0.5.1](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.5.0...idempotency-kit-v0.5.1) (2026-12-24)


### Bug Fixes

* find the record of a key passed with surrounding whitespace ([#79](https://github.com/bedrock-python/idempotency-kit/issues/79)) ([be6acb6](https://github.com/bedrock-python/idempotency-kit/commit/be6acb6d74e67d44dd206470e3c6434f28c0b5f7))
* give equal sets the same fingerprint in every process ([#80](https://github.com/bedrock-python/idempotency-kit/issues/80)) ([ecbe517](https://github.com/bedrock-python/idempotency-kit/commit/ecbe517c682b7d764acac0f0366faeb824b663b8))
* replay results of aliased Pydantic models instead of running the action again ([#78](https://github.com/bedrock-python/idempotency-kit/issues/78)) ([9924269](https://github.com/bedrock-python/idempotency-kit/commit/9924269934b2e6310e5d237969538c3ee422ef1e))
* save the result of a finished action when the call is cancelled ([#82](https://github.com/bedrock-python/idempotency-kit/issues/82)) ([1dd6b5c](https://github.com/bedrock-python/idempotency-kit/commit/1dd6b5c6262aab7773c16c6cd75959937dfbdc43))

## [0.5.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.4.1...idempotency-kit-v0.5.0) (2026-10-16)


### ⚠ BREAKING CHANGES

* coordinate() and @async_idempotent raise IdempotencyValidationError for an empty key, which used to mean "no idempotency", and for a key or operation that is whitespace-only, contains ":" or is too long, which used to run the action unprotected. Pass None, not "", when a request carries no key, and map IdempotencyValidationError to HTTP 400.

### Features

* let the coordinator fail closed when the idempotency store is unavailable ([#55](https://github.com/bedrock-python/idempotency-kit/issues/55)) ([c23aad6](https://github.com/bedrock-python/idempotency-kit/commit/c23aad645c5981768cafb71e127758188e9e1771)), closes [#53](https://github.com/bedrock-python/idempotency-kit/issues/53)


### Bug Fixes

* raise on an invalid idempotency key instead of running the action unprotected ([#54](https://github.com/bedrock-python/idempotency-kit/issues/54)) ([50c2fd3](https://github.com/bedrock-python/idempotency-kit/commit/50c2fd36d17a363affb1a85c435eec99afd94d71)), closes [#51](https://github.com/bedrock-python/idempotency-kit/issues/51)
* renew the reservation while the action runs ([#56](https://github.com/bedrock-python/idempotency-kit/issues/56)) ([e86c51f](https://github.com/bedrock-python/idempotency-kit/commit/e86c51f065ca512f3a0198a27b8b526f52c50a21)), closes [#52](https://github.com/bedrock-python/idempotency-kit/issues/52)

## [0.4.1](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.4.0...idempotency-kit-v0.4.1) (2026-09-15)


### Bug Fixes

* cache the Prometheus collector per prefix so a rebuilt container does not raise ([0d8cf4e](https://github.com/bedrock-python/idempotency-kit/commit/0d8cf4ef8faa45bd28786da9f1e48477e70c3478)), closes [#36](https://github.com/bedrock-python/idempotency-kit/issues/36)

## [0.4.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.3.0...idempotency-kit-v0.4.0) (2026-09-14)


### ⚠ BREAKING CHANGES

* AsyncRedisIdempotencyProvider requests redis.asyncio.Redis | RedisCluster, the key redis_client_kit.AsyncRedisClient names. A provider of your own annotated `-> Redis` no longer matches and the container fails at construction with GraphMissingFactoryError; annotate it `-> Redis | RedisCluster`.

### Bug Fixes

* request Redis | RedisCluster in the Dishka provider and read per slot on a cluster ([d31f171](https://github.com/bedrock-python/idempotency-kit/commit/d31f171622ccab208e3324662b00afac22f2d8cf)), closes [#32](https://github.com/bedrock-python/idempotency-kit/issues/32)

## [0.3.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.2.0...idempotency-kit-v0.3.0) (2026-09-07)


### ⚠ BREAKING CHANGES

* a second concurrent caller with the same key now waits for the first caller's result instead of running the action too, and coordinate() and the decorator can raise IdempotencyInProgressError. Pass in_flight="run" to the coordinator (or set it on the settings object) to keep the previous behaviour. AsyncIdempotencyRepository gained replace(record); a custom repository needs it, and the coordinator raises TypeError at construction without it unless in_flight="run". IdempotencyRecord gained status, which records written before this change read as "completed".

### Features

* reserve the key while the action runs ([#28](https://github.com/bedrock-python/idempotency-kit/issues/28)) ([0dbf68b](https://github.com/bedrock-python/idempotency-kit/commit/0dbf68b04ce5a54c18f041a35b77d1df2c043fb7)), closes [#26](https://github.com/bedrock-python/idempotency-kit/issues/26)
* store a fingerprint of the request and refuse a key reused for another ([#30](https://github.com/bedrock-python/idempotency-kit/issues/30)) ([78a9ca2](https://github.com/bedrock-python/idempotency-kit/commit/78a9ca2abb1b5d6a660d1bdf0b31f32a7da256d1)), closes [#27](https://github.com/bedrock-python/idempotency-kit/issues/27)

## [0.2.0](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.1.1...idempotency-kit-v0.2.0) (2026-09-06)


### ⚠ BREAKING CHANGES

* DEFAULT_TTL_MINUTES is 60 (was 30) and MAX_TTL_SECONDS is 2592000 (was 86400), so IdempotencyDomainService() built without arguments now keeps records for an hour and accepts a TTL of up to 30 days. Pass default_ttl_minutes=30 and max_ttl_seconds=86400 to keep the old values.

### Bug Fixes

* the defects the agents page turned up ([#22](https://github.com/bedrock-python/idempotency-kit/issues/22)) ([1573db4](https://github.com/bedrock-python/idempotency-kit/commit/1573db4774191598cad38b02e653b2656d3bb763))


### Documentation

* an upgrade note for the unified TTL defaults ([#25](https://github.com/bedrock-python/idempotency-kit/issues/25)) ([bb90e84](https://github.com/bedrock-python/idempotency-kit/commit/bb90e8453e0ac74856b354b34f01dfe495e9393c))

## [0.1.1](https://github.com/bedrock-python/idempotency-kit/compare/idempotency-kit-v0.1.0...idempotency-kit-v0.1.1) (2026-08-28)


### Bug Fixes

* **core:** store any JSON result and decide hit/miss on the record, not on None ([#8](https://github.com/bedrock-python/idempotency-kit/issues/8)) ([ddb537e](https://github.com/bedrock-python/idempotency-kit/commit/ddb537e8c39e5becb1a9b1ff7549bc11f40735d7)), closes [#6](https://github.com/bedrock-python/idempotency-kit/issues/6)
* **dishka:** provide the metrics collector from settings so the shipped providers build a container ([#9](https://github.com/bedrock-python/idempotency-kit/issues/9)) ([2a06416](https://github.com/bedrock-python/idempotency-kit/commit/2a064169a16332762d3ab62926c03d2f203482bd)), closes [#7](https://github.com/bedrock-python/idempotency-kit/issues/7)
* **release:** update version to 0.1.0 and fix release-please config ([016c6c4](https://github.com/bedrock-python/idempotency-kit/commit/016c6c42ba189291be56250192f9e6db7020f853))
* update publish workflow, release-please version search, gitignore ([#3](https://github.com/bedrock-python/idempotency-kit/issues/3)) ([9915f0e](https://github.com/bedrock-python/idempotency-kit/commit/9915f0e6e784b6d59375541e6244efaca694a0bb))

## 0.1.0 (2026-05-13)


### Bug Fixes

* **ci:** remove coverage threshold from integration tests ([b00f037](https://github.com/bedrock-python/idempotency-kit/commit/b00f03742925922e261790b0ee649055c31fdaae))
* **ci:** set integration test coverage threshold to 50% ([ed4e790](https://github.com/bedrock-python/idempotency-kit/commit/ed4e7907ff977916b0be11a6597a090b9ae11cab))


### Documentation

* rewrite README to match library style with badges ([cebded3](https://github.com/bedrock-python/idempotency-kit/commit/cebded360b4c0c37d7604efd230574b4464f47c8))

## Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
