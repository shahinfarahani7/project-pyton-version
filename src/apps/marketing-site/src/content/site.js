export const navLinks = [
  { name: 'how-it-works', label: 'How it works' },
  { name: 'use-cases', label: 'Use cases' },
  { name: 'security', label: 'Security' },
  { name: 'workers', label: 'Workers' },
  { name: 'developers', label: 'Developers' },
];

export const hero = {
  eyebrow: 'Edge-first AI inference',
  title: 'Run AI tasks on everyday phones — with your first month free.',
  titleHighlight: 'your first month free',
  subtitle:
    'FibonAI sends document, vision, and language tasks to at least three verified phones, returns only the answer they agree on, and keeps a full audit trail — with explicit cloud fallback when your policy allows.',
  primaryCta: { label: 'Talk to sales', to: 'contact' },
  secondaryCta: { label: 'View documentation', to: 'docs' },
  intro: {
    eyebrow: 'FibonAI · AI on everyday phones',
    title: 'Your AI tasks, solved by a network of phones.',
    body: 'Send a document, image, or text. Three phones work on it, and you only get the answer they agree on.',
    discover: 'Discover how it works',
    skip: 'Skip intro',
  },
};

export const stats = [
  { value: '60+', label: 'Task types in catalog', icon: '⬡' },
  { value: '1 month', label: 'Free to start, API included', icon: '✦' },
  { value: '3+', label: 'Phones check every task', icon: '◈' },
  { value: 'Audit', label: 'Full event trail', icon: '⛨' },
];

export const trustBadges = [
  { icon: '⛨', label: 'Signed models' },
  { icon: '✦', label: 'First month free' },
  { icon: '◎', label: '3-phone consensus' },
  { icon: '◈', label: 'Edge-preferred routing' },
  { icon: '⬡', label: '60+ task types' },
  { icon: '✓', label: 'Signed webhooks' },
  { icon: '⟡', label: 'Async + webhooks' },
  { icon: '⛓', label: 'Full audit trail' },
  { icon: '◎', label: 'Verification tiers' },
];

export const pillars = [
  {
    icon: '◈',
    title: 'Edge-preferred execution',
    body: 'Workloads run on opted-in devices when policy and SLA allow. Cloud fallback is never silent — the reason is recorded.',
  },
  {
    icon: '✦',
    title: 'First month free',
    body: 'New accounts get a free first month with free API access. Each task is assessed for difficulty first, so you know how many credits it uses before it runs.',
  },
  {
    icon: '⛨',
    title: 'Consensus, not trust',
    body: 'Every task goes to at least three independent phones. Only the answer they agree on comes back to you; cheating devices are warned, then removed.',
  },
];

export const flowSteps = [
  {
    step: '01',
    title: 'Submit a task',
    body: 'Upload a document, image, or text payload via portal or API. Attach instructions and pick a task type from the catalog.',
  },
  {
    step: '02',
    title: 'Quick assessment',
    body: 'FibonAI checks the task is safe, estimates its difficulty and time, and shows how many credits it uses — never a price.',
  },
  {
    step: '03',
    title: 'Edge execution',
    body: 'The platform sends the task to at least three eligible phones. Each runs signed on-device models and streams lifecycle events to your workspace.',
  },
  {
    step: '04',
    title: 'Consensus & result',
    body: 'Answers are compared and only the agreed result lands in your portal or webhook. Every attempt, revision, and credit event stays in the ledger.',
  },
];

export const useCaseGroups = [
  {
    title: 'Document intelligence',
    items: ['Invoice & receipt OCR', 'Structured field extraction', 'Document verification', 'Quality scoring'],
  },
  {
    title: 'Vision & moderation',
    items: ['Image classification', 'NSFW & safety checks', 'Catalog tagging', 'Duplicate detection'],
  },
  {
    title: 'Language & NLP',
    items: ['Summarization', 'Translation', 'Text moderation', 'Embedding & generation'],
  },
  {
    title: 'ML operations',
    items: ['Label verification', 'Consensus validation', 'Active-learning pre-label', 'Dataset cleanup'],
  },
];

export const consensusSteps = [
  { step: 'Assess', detail: 'difficulty', outcome: 'credits shown' },
  { step: 'Dispatch', detail: '3+ phones', outcome: 'run independently' },
  { step: 'Compare', detail: 'consensus', outcome: '2 of 3 agree' },
  { step: 'Retry', detail: '+2 phones', outcome: 'max 10 rounds' },
  { step: 'Deliver', detail: 'agreed only', outcome: 'result + audit' },
];

export const taskFeed = [
  { task: 'document.ocr', file: 'invoice-2291.pdf', meta: 'assessed · 3 phones agree', status: 'ok' },
  { task: 'text.summarize', file: 'board-minutes.txt', meta: 'difficulty 2 · consensus reached', status: 'ok' },
  { task: 'document.verify', file: 'id-scan.png', meta: 'held · cloud not allowed by policy', status: 'held' },
  { task: 'image.classify', file: 'shelf-photo.jpg', meta: 'free credit · 3 phones agree', status: 'ok' },
  { task: 'text.translate', file: 'terms-de.txt', meta: 'cloud fallback · reason recorded', status: 'ok' },
  { task: 'document.ocr', file: 'receipt-118.jpg', meta: 'round 2 · 3 of 5 agree', status: 'ok' },
];

export const assessmentSample = [
  '{',
  '  "task_type": "document.ocr",',
  '  "difficulty": 1,',
  '  "credits": 1,',
  '  "workers": 3,',
  '  "consensus": "min_2_of_3",',
  '  "fallback": "allowed_with_reason",',
  '  "policy_hash": "sha256:9f2c…e41a"',
  '}',
];

export const taskCards = [
  { glyph: 'OCR', title: 'Document OCR', body: 'Invoices, receipts, and forms to structured text.', input: 'PDF or image', to: 'models' },
  { glyph: 'IMG', title: 'Image classify', body: 'Catalog tagging and safety checks on images.', input: 'Image', to: 'models' },
  { glyph: 'TXT', title: 'Text translate', body: 'Contracts, tickets, and support text across languages.', input: 'Text', to: 'models' },
];

export const capabilityChips = [
  { icon: '✦', label: 'First month free' },
  { icon: '◎', label: '3-phone consensus' },
  { icon: '⌖', label: 'Cloud only if allowed' },
  { icon: '⚯', label: 'Signed webhooks' },
  { icon: '⛨', label: 'Signed models' },
  { icon: '◎', label: 'Verification tiers' },
  { icon: '⛓', label: 'Full audit trail' },
  { icon: '↻', label: 'Idempotent creates' },
  { icon: '⇄', label: 'Replay & dead-letter' },
];

export const portalNav = ['Tasks', 'Credits', 'Workers', 'Audit log'];

export const portalFields = [
  { label: 'Task type', value: 'document.ocr' },
  { label: 'Input', value: 'invoice-2291.pdf' },
  { label: 'Verification', value: 'standard' },
  { label: 'Cloud fallback', value: 'only if allowed' },
];

export const integrations = ['REST', 'SSE', 'JSON', 'Hooks', 'API', 'Docs'];

export const fanTargets = [
  { label: 'Edge', tone: 'edge' },
  { label: 'Cloud', tone: 'cloud' },
  { label: 'Hook', tone: 'hook' },
  { label: 'Ledger', tone: 'ledger' },
];

export const securityFeatures = [
  {
    glyph: 'WS',
    title: 'Tenant isolation',
    body: 'Workspace-scoped row-level security on every customer table.',
  },
  {
    glyph: 'SH',
    title: 'Signed models',
    body: "Workers check each model's signature and SHA-256 before it runs. A model that does not match is never executed.",
  },
  {
    glyph: 'ID',
    title: 'Private by design',
    body: 'Workers never see who sent a task. Temporary inputs are deleted within 15 minutes.',
  },
  {
    glyph: 'CL',
    title: 'No silent fallback',
    body: 'Cloud runs only when your policy allows it, and the reason is recorded on the task.',
  },
  {
    glyph: 'EV',
    title: 'Durable events',
    body: 'A transactional outbox in PostgreSQL, signed webhooks with retries, and a dead-letter queue.',
  },
  {
    glyph: 'AU',
    title: 'Full audit trail',
    body: 'Every attempt, routing decision, and credit event is recorded in the workspace ledger.',
  },
];

export const executionPolicies = [
  { id: 'edge_only', title: 'Edge only', body: 'Tasks run only on opted-in phones. Nothing goes to the cloud.' },
  { id: 'edge_preferred', title: 'Edge preferred', body: 'Phones first. Cloud only as a fallback, and the reason is recorded.', isDefault: true },
  { id: 'cloud_permitted', title: 'Cloud permitted', body: 'Cloud capacity may be used alongside phones. The route is still recorded on every task.' },
];

export const workerPoints = [
  'Explicit availability toggle — tasks run only while you opt in.',
  'Work pauses automatically below 20% battery or when the phone gets too hot.',
  'Earn FibonAI tokens when your answer matches the consensus. No guaranteed income.',
  'Not crypto mining — on-device AI inference for assigned tasks only.',
  'A notification shows while a task is running.',
  'Models are signed, and the app checks them before they run.',
];

export const developerPoints = [
  'Async task lifecycle with webhooks and idempotent create APIs.',
  'A public OpenAPI contract for tasks, results, and webhooks.',
  'Start in the customer portal, then send the same tasks through the API.',
  'Task types span OCR, vision, moderation, NLP, and ML validation.',
  'Every result is checked by at least three phones before it is delivered.',
  'Contact us for production API keys and webhook setup.',
];

export const contactChannels = [
  { label: 'Sales & enterprise', value: 'sales@fibonai.app' },
  { label: 'Developer support', value: 'developers@fibonai.app' },
  { label: 'Security & privacy', value: 'security@fibonai.app' },
];

export const legalLinks = [
  { label: 'Privacy Policy', slug: 'privacy' },
  { label: 'Terms of Service', slug: 'terms' },
  { label: 'Worker Participation Terms', slug: 'workers' },
  { label: 'Data Processing Addendum', slug: 'dpa' },
];

export const catalogGroups = [
  { id: 'documents', label: 'Documents & OCR' },
  { id: 'vision', label: 'Vision & catalog' },
  { id: 'safety', label: 'Safety & moderation' },
  { id: 'language', label: 'Language & audio' },
  { id: 'ai-checks', label: 'AI output checks' },
  { id: 'data', label: 'ML & datasets' },
];

export const taskCatalog = [
  { code: 'document.extract', name: 'Field extraction', group: 'documents' },
  { code: 'document.ocr', name: 'Document OCR', group: 'documents' },
  { code: 'document.verify', name: 'Document verification', group: 'documents' },
  { code: 'extract.amount', name: 'Extract amount', group: 'documents' },
  { code: 'extract.date', name: 'Extract date', group: 'documents' },
  { code: 'extract.document_type', name: 'Detect document type', group: 'documents' },
  { code: 'extract.order_number', name: 'Extract order number', group: 'documents' },
  { code: 'ocr.invoice', name: 'Invoice OCR', group: 'documents' },
  { code: 'ocr.product_label', name: 'Product label OCR', group: 'documents' },
  { code: 'ocr.receipt', name: 'Receipt OCR', group: 'documents' },
  { code: 'ocr.simple_form', name: 'Simple form OCR', group: 'documents' },
  { code: 'quality.document_image', name: 'Document image quality', group: 'documents' },
  { code: 'catalog.brand_logo', name: 'Brand logo detection', group: 'vision' },
  { code: 'catalog.duplicate_image', name: 'Duplicate image detection', group: 'vision' },
  { code: 'catalog.fake_listing', name: 'Fake listing detection', group: 'vision' },
  { code: 'catalog.image_tagging', name: 'Image tagging', group: 'vision' },
  { code: 'catalog.product_classification', name: 'Product classification', group: 'vision' },
  { code: 'catalog.product_quality_score', name: 'Product quality score', group: 'vision' },
  { code: 'catalog.prohibited_product', name: 'Prohibited product check', group: 'vision' },
  { code: 'image.classify', name: 'Image classification', group: 'vision' },
  { code: 'image.detect', name: 'Object detection', group: 'vision' },
  { code: 'image.remove_background', name: 'Background removal', group: 'vision' },
  { code: 'quality.blurry_image', name: 'Blurry image check', group: 'vision' },
  { code: 'vision.analyze', name: 'Image analysis', group: 'vision' },
  { code: 'moderation.generated_image', name: 'Generated image moderation', group: 'safety' },
  { code: 'moderation.profanity', name: 'Profanity filter', group: 'safety' },
  { code: 'moderation.profile_image', name: 'Profile image moderation', group: 'safety' },
  { code: 'moderation.prompt_safety', name: 'Prompt safety', group: 'safety' },
  { code: 'moderation.spam_comment', name: 'Spam comment detection', group: 'safety' },
  { code: 'moderation.text', name: 'Text moderation', group: 'safety' },
  { code: 'safety.nsfw_detection', name: 'NSFW detection', group: 'safety' },
  { code: 'safety.unsafe_image', name: 'Unsafe image check', group: 'safety' },
  { code: 'safety.violence_detection', name: 'Violence detection', group: 'safety' },
  { code: 'safety.weapon_detection', name: 'Weapon detection', group: 'safety' },
  { code: 'audio.transcribe', name: 'Audio transcription', group: 'language' },
  { code: 'nlp.language_detection', name: 'Language detection', group: 'language' },
  { code: 'nlp.spam_fraud_classification', name: 'Spam & fraud classification', group: 'language' },
  { code: 'nlp.text_classification', name: 'Topic classification', group: 'language' },
  { code: 'review.fake_detection', name: 'Fake review detection', group: 'language' },
  { code: 'review.sentiment', name: 'Review sentiment', group: 'language' },
  { code: 'review.topic_tagging', name: 'Review topic tagging', group: 'language' },
  { code: 'text.classify', name: 'Text classification', group: 'language' },
  { code: 'text.direct', name: 'Direct text task', group: 'language' },
  { code: 'text.embedding', name: 'Text embeddings', group: 'language' },
  { code: 'text.generate', name: 'Text generation', group: 'language' },
  { code: 'text.summarize', name: 'Summarization', group: 'language' },
  { code: 'text.translate', name: 'Translation', group: 'language' },
  { code: 'llm.ai_tag_validation', name: 'AI tag validation', group: 'ai-checks' },
  { code: 'llm.answer_quality_score', name: 'Answer quality score', group: 'ai-checks' },
  { code: 'llm.caption_validation', name: 'Caption validation', group: 'ai-checks' },
  { code: 'llm.hallucination_check', name: 'Hallucination check', group: 'ai-checks' },
  { code: 'llm.image_output_safety', name: 'Image output safety', group: 'ai-checks' },
  { code: 'llm.ocr_output_validation', name: 'OCR output validation', group: 'ai-checks' },
  { code: 'llm.policy_violation', name: 'Policy violation check', group: 'ai-checks' },
  { code: 'llm.prompt_output_consistency', name: 'Prompt-output consistency', group: 'ai-checks' },
  { code: 'llm.summary_verification', name: 'Summary verification', group: 'ai-checks' },
  { code: 'llm.suspicious_output', name: 'Suspicious output check', group: 'ai-checks' },
  { code: 'dataset.duplicate_cleanup', name: 'Duplicate cleanup', group: 'data' },
  { code: 'dataset.label_verification', name: 'Label verification', group: 'data' },
  { code: 'dataset.low_quality_removal', name: 'Low-quality removal', group: 'data' },
  { code: 'ml.active_learning_prelabel', name: 'Active-learning pre-label', group: 'data' },
  { code: 'ml.bot_abuse_risk', name: 'Bot abuse risk', group: 'data' },
  { code: 'ml.consensus_label_validation', name: 'Consensus label validation', group: 'data' },
  { code: 'ml.human_verification_quality', name: 'Human label quality', group: 'data' },
];

export const statusComponents = [
  { name: 'Customer portal', role: 'Where you submit tasks and watch their status.', glyph: '▢' },
  { name: 'API gateway', role: 'The public REST API that portal and integrations call.', glyph: '{}' },
  { name: 'Worker registry', role: 'Assesses each task and assigns it to eligible phones.', glyph: '⇄' },
  { name: 'Worker network', role: 'Phones that run the task on-device with signed models.', glyph: '◫' },
  { name: 'Event delivery', role: 'Live task events and signed webhooks, with retries.', glyph: '↻' },
];
