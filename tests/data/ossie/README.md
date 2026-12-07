# Ossie test data

`ossie-0.1.1.schema.json` is the Apache Ossie (formerly Open Semantic Interchange) core JSON
Schema for specification version 0.1.1, copied unchanged from `core-spec/osi-schema.json` at
tag `osi-0.1.1-rc1` of https://github.com/apache/ossie under the Apache License 2.0 (the same
copy s-layer-semantic-formats tests with). That tag's `LICENSE` and `NOTICE` sit beside it as
`LICENSE-ossie` and `NOTICE-ossie`. `tests/test_ossie.py` checks every document
`export-ossie` writes against it. Replace it, don't edit it, when a later Ossie version is
supported.
