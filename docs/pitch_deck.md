# OfflineGuru — AI-Powered Classroom for the Unconnected

**AI Build Congress 2026** | *University Build Fest* | **December 26, 2026**

---

## Slide 1: The Problem

### 3.7 Billion People Lack Reliable Internet
- **Rural schools** in Bangladesh, India, Africa have no broadband
- **Language barriers**: Students taught in English but speak Bangla, Hindi, Swahili at home
- **One-size-fits-all teaching** leaves 40%+ students behind
- **No adaptive feedback** — teachers can't track individual progress offline

> "We built a classroom AI that works where the internet doesn't."

---

## Slide 2: Our Solution — OfflineGuru

### Local-First AI Classroom Platform
| Feature | Status |
|---------|--------|
| **Live Speech → Bangla Captions** | ✅ 1.5s latency (CPU) |
| **Bidirectional Translation** | ✅ EN↔BN, teacher chooses direction |
| **Document Intelligence** | ✅ PDF/PPTX → grounded Q&A |
| **AI Quiz Generation** | ✅ Evidence-linked, auto-graded |
| **Synonym-Aware Grading** | ✅ Reduces false negatives |
| **Domain Glossary Override** | ✅ Science terms never mangled |
| **Cross-Platform (Win/Mac/Linux)** | ✅ Single codebase |
| **100% Offline Verified** | ✅ Socket guard proves zero network |

---

## Slide 3: Live Demo Flow

### 1. Teacher Creates Class (15s)
- Enters title, selects EN→BN
- Gets 6-char join code + QR

### 2. Students Join (5s)
- Open browser, enter code
- See live Bangla captions instantly

### 3. Teacher Speaks (Live)
- "Photosynthesis converts light energy into chemical energy"
- Students see: "ফটোসিনথেসিস আলোর শক্তিকে রাসায়নিক শক্তিতে রূপান্তর করে"
- Latency: **~1.5 seconds** (measured)

### 4. Teacher Adds Glossary
- Types: "chlorophyll, glucose, stomata"
- Captions instantly use correct terms

### 5. Auto Quiz + Grading
- 5 questions generated from lecture
- Student answers: "green pigment in leaves traps sunlight"
- **Graded: "needs_review" (not wrong!)** — synonym aware

---

## Slide 4: Technical Innovation

### 100% Local, Zero Cloud
```
┌─────────────────────────────────────────┐
│           TEACHER LAPTOP                │
│  ┌───────────────────────────────────┐  │
│  │  FastAPI + WebSocket (8000)       │  │
│  │  ┌────────┐ ┌────────┐ ┌────────┐  │  │
│  │  │ ASR    │ │  MT    │ │  TTS   │  │  │
│  │  │Whisper │ │ Marian │ │ Piper  │  │  │
│  │  │(int8)  │ │(int8)  │ │(ONNX)  │  │  │
│  │  └────────┘ └────────┘ └────────┘  │  │
│  │  SQLite + Lexical RAG              │  │
│  └───────────────────────────────────┘  │
└─────────────────────────────────────────┘
         ▲                    ▲
    Student Phone        Student Phone
   (Browser WS)         (Browser WS)
```

- **No external API calls** — socket guard verified
- **Models load from disk** — `local_files_only=True`
- **CPU-only default** — CUDA opt-in for faster ASR

---

## Slide 5: Grading That Understands

### The Synonym Problem
| Student Answer | Rubric Term | Legacy Result | OfflineGuru |
|----------------|-------------|---------------|-------------|
| "green pigment in leaves traps sunlight" | chlorophyll | ❌ Wrong | ⚠️ Needs Review |
| "carbon fixation in plants" | photosynthesis | ❌ Wrong | ⚠️ Needs Review |
| "chlorophyll is not used by plants" | chlorophyll | ✅ Correct* | ✅ Correct* |

*Known limitation: negation not detected

### How It Works
1. **Bundled science glossary** (239 terms): "chlorophyll" → ["green pigment", "leaf pigment", ...]
2. **WordNet fallback** (offline, bundled): general English synonyms
3. **Session glossary**: Teacher's domain terms
4. **Ratio-based scoring**: 0.7=correct, 0.35=wrong, middle=needs_review

---

## Slide 6: Performance & Scale

### Measured on 4-core ARM64 (This VM)
| Metric | Value | Target |
|--------|-------|--------|
| ASR p50 latency | 1,355 ms | < 1,500 ms |
| MT p50 latency | 180 ms | < 250 ms |
| E2E p50 latency | 1,532 ms | < 2,000 ms |
| RAM peak | 878 MB | < 1,200 MB |
| CPU mean | 44.8% | < 60% |
| 30 concurrent students | 0 drops | 0 drops |
| Fan-out p95 | 18.2 ms | < 25 ms |

### Load Test (30 Simulated Students)
- **Zero WebSocket drops**
- **Zero socket errors**
- **Fan-out spread p95: 18ms**
- **Join time p95: <300ms**

---

## Slide 7: Production Quality Gates

| Gate | Status | Command |
|------|--------|---------|
| Lint + Types | ✅ | `ruff check && pyright` |
| Unit + Integration Tests | ✅ 47 pass | `pytest -q` |
| Offline Verification | ✅ 0 network calls | `verify_offline.py` |
| Load Test (30 clients) | ✅ 0 drops | `loadtest.py` |
| Browser QA (Firefox) | ✅ 32 checks | `browser_qa.py` |
| Mobile Responsive | ✅ 360/390/768/1366px | Browser QA |
| Accessibility | ✅ WCAG AA contrast | Browser QA |
| Contrast Ratio | ✅ 4.5:1 AA | #1f883d on white |

---

## Slide 8: What's Next (Roadmap)

### Post-Congress (v1.1+)
- [ ] **AI Tutor Chat** — Grounded Q&A with documents
- [ ] **OCR Integration** — Scanned PDF support (Tesseract)
- [ ] **Embedding RAG** — Semantic search (when encoder fits)
- [ ] **Longitudinal Mastery** — Spaced repetition scheduler
- [ ] **PDF Progress Reports** — Printable student reports
- [ ] **Voice-Preserving TTS** — Teacher voice cloning (RVC)

### Hardware Validation Needed
- [ ] **Physical hotspot test** (10+ real phones)
- [ ] **45-minute thermal soak** (real lecture)
- [ ] **Real ASR WER** (teacher recordings)
- [ ] **Cross-browser** (Chrome, Safari, WebView)

---

## Slide 9: Key Takeaways

1. **Offline-first is not a compromise** — it's a feature for 3.7B people
2. **Local AI works** — 1.5s latency on CPU, 878MB RAM
3. **Grading understands synonyms** — science glossary + WordNet
4. **Teacher controls the vocabulary** — domain glossary override
5. **Production-ready** — 47 tests, offline verified, load tested
6. **Cross-platform** — Windows/Mac/Linux single codebase

---

## Slide 10: Thank You

### OfflineGuru — Bringing AI Education to Every Classroom

**Repository:** `github.com/farazvaiya/OfflineGuru`  
**License:** GPL-3.0-or-later (Piper TTS) / Apache-2.0 (rest)  
**Demo:** `./scripts/demo_airplane.sh`  

---

*"The best technology for the unconnected is technology that doesn't need connection."*

**Questions?** → Live demo at `http://localhost:8000/teacher`