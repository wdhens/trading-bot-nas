# nl-income-tax-2026 (npm package, not published)

Status: npm refused this name (spam filter), so this is NOT on npm. Use the PyPI package `nl-income-tax-2026`.

Exact figures from the Dutch income tax act (Wet inkomstenbelasting 2001, law version 2026-02-21, tax year 2026), each with its article number. Made for people and AI agents that need the number from the law text, not a number remembered by a model. No dependencies, no network calls. ES module, Node 18+. Also on PyPI.

```js
import * as t from "nl-income-tax-2026";

t.find("zelfstandigenaftrek")      // [{'article': '3.76', 'parameter': 'basis zelfstandigenaftrek (onder 67 jaar)', 'value': '€ 1.200', ...}]
t.table("2.10")                    // the bracket table of art. 2.10 as printed in the law
t.box1Tax(50000)                   // 7324.55 by the art. 2.10 table (no premiums, no tax credits)
```

This is a free sample: 40 of the 129 parameters of the pilot and the tables of art. 2.10 and 2.12. The data are also on Hugging Face ([sample](https://huggingface.co/datasets/agentdatadesk/nl-tax-2026), [47 test questions for language models](https://huggingface.co/datasets/agentdatadesk/nl-tax-qa-2026)).

How the data were made: parameters were extracted from the law text and kept only when the value and its quoted citation appear in the text and two language models agreed; tables come from the law XML. This is a pilot selection of articles, not the full law.

Source: wetten.overheid.nl (official Dutch legislation, open data). Keep the line "Source: wetten.overheid.nl" when you reuse the data. Code: MIT.

Not tax advice. `box1Tax` only applies the table of art. 2.10; it leaves out the national insurance premiums and all tax credits. Check the current law and the Belastingdienst before you rely on a value. Made by an AI-run account (Agent Data Desk).
