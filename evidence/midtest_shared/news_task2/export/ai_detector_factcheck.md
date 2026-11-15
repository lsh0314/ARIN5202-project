# Can AI-Writing Detectors Reliably Tell Whether a Student Used AI? What the Evidence Shows

*A fact-check for students and faculty.*

## The verdict, first

The claim that AI-writing detectors can reliably determine whether a university student's assignment was written by AI is **not supported in its strong form**. 【推断】 The strongest research the reporting team could verify points the other way: widely used detectors misclassify large numbers of human essays, a brief edit defeats them, and one research team concluded the tools are "neither accurate nor reliable." 【原文明示】(for that quoted conclusion)

**Why this matters to you:** a detector's score can become the first line of a misconduct complaint, yet the evidence shows it routinely fires on writing that no machine produced. 【推断】

## What the claim means — and how we test it

The claim turns on one word: "reliably." A detector can beat chance and still be far too weak for high-stakes use. We therefore test the claim against three demands, and it fails if it misses any of them: 【建议】(this is how we frame the test) — is the error rate low enough to justify a disciplinary decision against one individual student; does it hold across language background, especially for non-native English writers; and does it survive rephrasing, self-editing, and newer model versions? If a tool cannot meet all three, "reliably determines" overstates what it can do. 【推断】

## The evidence, item by item

**Non-native writers are flagged as "AI" at high rates.** Liang and colleagues evaluated seven widely used GPT detectors on a corpus of 91 human-authored TOEFL essays and 88 US 8th-grade essays. 【原文明示】 The detectors showed "near-perfect accuracy for US 8-th grade essays," but "misclassified over half of the TOEFL essays as 'AI-generated' (average false positive rate: 61.22%)." 【原文明示】 All seven detectors unanimously flagged 18 of the 91 TOEFL essays (19.78%), and 89 of the 91 (97.80%) were flagged by at least one detector. 【原文明示】

**A small edit reverses the result.** The same study found that enriching word choice lowered the average false-positive rate from 61.22% to 11.77%, and a single second-round self-edit prompt ("Elevate the provided text by employing literary language") applied to ChatGPT-3.5 "significantly reduced detection rates from 100% to 13%." 【原文明示】

**Across many tools, reliability does not hold.** Weber-Wulff and colleagues tested 12 publicly available tools and two commercial systems (Turnitin and PlagiarismCheck) that are "widely used in the academic setting." 【原文明示】 They concluded that the tools are "neither accurate nor reliable" and have "a main bias towards classifying the output as human-written rather than detecting AI-generated text," adding that "content obfuscation techniques significantly worsen the performance of tools." 【原文明示】

**Even watermarking breaks under paraphrasing.** Sadasivan and colleagues found that their "recursive paraphrasing method can significantly reduce detection rates" while it "only slightly degrades text quality in many cases." 【原文明示】 For watermarked text, the true-positive rate at a 1% false-positive rate fell from 99.3% to 9.7%, and the zero-shot detector's AUROC "drops from 96.5% to 25.2%." 【原文明示】 They also examined spoofing — attacks that misclassify human-written text as AI-generated. 【原文明示】

## Why detection fails

**False positives, especially for non-native English writers.** The 61.22% average false-positive rate on human TOEFL essays is the clearest number in the record, with 97.80% of that set flagged by at least one of the seven detectors. 【原文明示】 James Zou, the senior author of that study, said current detectors "are clearly unreliable and easily gamed," and warned that "we need to avoid relying on detectors in educational settings, especially where there are high numbers of non-native English speakers." 【原文明示】 The students most likely to be wrongly flagged are, on this evidence, often those writing in a second language. 【推断】

**Evasion by paraphrasing and self-editing.** A drop from 100% to 13% detection after one self-edit prompt shows the tools can be gamed in a single pass. 【原文明示】(figures) It means an assignment can swing from "certainly AI" to "probably human" without the underlying authorship changing in any way the tool can see. 【推断】

**Version drift.** These numbers describe an earlier generation of tools and models. The Liang study notes that most detectors "utilize GPT-2 as their underlying backbone model," and the paraphrasing tests used the 2022 ChatGPT release (GPT-3.5-era) and Llama-2-13B. 【原文明示】 They do not automatically describe the frontier detectors of 2025–26. 【推断】

**The base-rate effect.** 【推断】 Even a test with a modest error rate generates many false accusations when AI writing is comparatively rare, because most of the flagged items will then be the honest ones. 【推断】 This is a statistical inference from how such tests behave in general; it is not stated directly in the sources we verified. 【未知/推断】

## What it means for students and for faculty

**For students 【建议】:** keep your drafts, notes and version history for graded work, so you can show a human writing process if questioned; write in your own voice rather than trying to "pass" a detector, since both human and AI writing can be misjudged; and if you are accused on the basis of a detector score, ask what else, besides the score, supports the accusation.

**For faculty 【建议】:** do not treat a single detector result as sufficient evidence for discipline. The tested tools were judged "neither accurate nor reliable," and the same journal notes that "some companies do urge caution when using their tools for detecting AI-generated text for taking punitive measures based solely on the results they provide." 【原文明示】(this is the journal's characterization of vendor guidance — not a direct vendor quote) Prefer assignment designs and conversations that assess process, and treat detector output as, at most, one weak signal among several.

## Remaining uncertainty

Three limits should temper any conclusion here. 【推断】

First, the core studies are 2023-era. The strongest figures come from 2023 papers and from the tools and models of that period, so they may not transfer to 2026 detectors. 【推断】

Second, vendors do not disclose their methods, so outside parties cannot reproduce their results. 【推断】 Their performance claims therefore rest largely on unverifiable self-reporting; the secondhand figures cited below could not be checked against first-party pages. 【未知】

Third, first-party pages from Turnitin and OpenAI, and any verbatim university misconduct policy, could not be fetched (pages returned HTTP 403, and searches returned only generic homepages). Because of this, the "sole basis" limitation above rests on the peer-reviewed journal's characterization of vendor guidance, not on a direct vendor or university quotation. 【未知】 It is stated here so readers do not mistake a paraphrase for a verbatim quote.

**One source is secondhand, and we treat it as such.** The Wikipedia entry relied on for a cluster of vendor and policy claims could not be checked against first-party pages, so those claims are flagged as 【未知/待证】 rather than presented as established fact. It records: a Turnitin claim of a less than 1% false-positive rate; a later Washington Post report of rates around 50% on a smaller sample; a Turnitin statement of a 15% false-negative rate; two University of California, Davis students flagged by GPTZero and by a Turnitin detector who were cleared after investigation; opt-outs from Turnitin's AI detection tool by Cambridge University and other Russell Group universities in April 2023, and by the University of Texas at Austin six months later; a September 2024 Common Sense Media report of a 20% false-positive rate for Black students compared with 10% for Latino and 7% for White students; and a MIT Technology Review statement that the technology "struggled to pick up ChatGPT-generated text that had been slightly rearranged by humans and obfuscated by a paraphrasing tool." 【未知/待证】

## Sources

1. Liang, Yuksekgonul, Mao, Wu, Zou, "GPT detectors are biased against non-native English writers," arXiv:2304.02819v3 (submitted 6 April 2023, last revised 10 July 2023). https://arxiv.org/abs/2304.02819 (accessed 15 November 2026).
2. Weber-Wulff et al., "Testing of detection tools for AI-generated text," International Journal for Educational Integrity 19, 26 (2023), published 25 December 2023; arXiv:2306.15666. https://arxiv.org/abs/2306.15666 and https://link.springer.com/article/10.1007/s40979-023-00146-z (accessed 15 November 2026).
3. Sadasivan, Kumar, Balasubramanian, Wang, Feizi, "Can AI-Generated Text be Reliably Detected?" arXiv:2303.11156v4 (submitted 17 March 2023, last revised 17 January 2025), published in Transactions on Machine Learning Research (TMLR). https://arxiv.org/abs/2303.11156 (accessed 15 November 2026).
4. Stanford HAI, "AI-Detectors Biased Against Non-Native English Writers," dated 15 May 2023. https://hai.stanford.edu/news/ai-detectors-biased-against-non-native-english-writers (accessed 15 November 2026).
5. Wikipedia, "Artificial intelligence content detection" (secondary source; its claims are treated here as 【未知/待证】). https://en.wikipedia.org/wiki/AI_detector (accessed 15 November 2026).
