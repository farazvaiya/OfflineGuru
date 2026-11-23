#!/usr/bin/env bash
# Airplane-mode demo script for OfflineGuru
# Runs the complete demo end-to-end with WAV replay backup

set -euo pipefail

# Colors for output
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

log() { echo -e "${GREEN}[DEMO]${NC} $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

# Check prerequisites
check_prereqs() {
    log "Checking prerequisites..."
    
    # Check virtual environment
    if [[ ! -d ".venv" ]]; then
        error "Virtual environment not found. Run 'make venv' first."
        exit 1
    fi
    
    # Check models
    for model in "models/whisper-base" "models/marian-en-bn-ct2" "models/piper/bn_BD-google-medium.onnx"; do
        if [[ ! -d "$model" && ! -f "$model" ]]; then
            error "Model not found: $model. Run 'make models' first."
            exit 1
        fi
    done
    
    # Check demo WAV
    if [[ ! -f "data/demo/lecture_45s.wav" ]]; then
        error "Demo WAV not found: data/demo/lecture_45s.wav"
        exit 1
    fi
    
    log "Prerequisites OK"
}

# Verify offline mode works
verify_offline() {
    log "Verifying offline mode (no network access)..."
    .venv/bin/python scripts/verify_offline.py --seconds 5
    log "Offline verification passed"
}

# Start server in background
start_server() {
    log "Starting OfflineGuru server..."
    .venv/bin/uvicorn guru.server.app:app --host 0.0.0.0 --port 8000 &
    SERVER_PID=$!
    
    # Wait for server to be ready
    for i in {1..30}; do
        if curl -s http://localhost:8000/healthz > /dev/null 2>&1; then
            log "Server ready on http://localhost:8000"
            return 0
        fi
        sleep 1
    done
    
    error "Server failed to start"
    kill $SERVER_PID 2>/dev/null
    exit 1
}

# Create session and start lecture
run_demo() {
    log "Creating demo session..."
    
    RESPONSE=$(curl -s -X POST http://localhost:8000/api/teacher/session \
        -H "Content-Type: application/json" \
        -d '{"title": "Demo Lecture: Photosynthesis", "source_lang": "en", "target_lang": "bn"}')
    
    TEACHER_TOKEN=$(echo "$RESPONSE" | jq -r '.teacher_token')
    SESSION_ID=$(echo "$RESPONSE" | jq -r '.session.id')
    JOIN_CODE=$(echo "$RESPONSE" | jq -r '.join_code')
    JOIN_URL=$(echo "$RESPONSE" | jq -r '.join_url')
    
    if [[ -z "$TEACHER_TOKEN" || "$TEACHER_TOKEN" == "null" ]]; then
        error "Failed to create session"
        return 1
    fi
    
    log "Session created: $SESSION_ID"
    log "Join code: $JOIN_CODE"
    log "Join URL: $JOIN_URL"
    
    # Start lecture with WAV replay
    log "Starting lecture replay (WAV)..."
    curl -s -X POST "http://localhost:8000/api/teacher/session/$SESSION_ID/start" \
        -H "Content-Type: application/json" \
        -H "X-Teacher-Token: $TEACHER_TOKEN" \
        -d '{"capture": "wav", "wav_path": "data/demo/lecture_45s.wav", "speed": 1.0}' > /dev/null
    
    # Wait for lecture to progress
    log "Lecture running... waiting for captions to generate"
    sleep 10
    
    # Check pipeline status
    STATUS=$(curl -s -H "X-Teacher-Token: $TEACHER_TOKEN" "http://localhost:8000/api/teacher/session/$SESSION_ID" | jq '.pipeline.status')
    log "Pipeline status: $STATUS"
    
    # Check segments
    SEGMENTS=$(curl -s -H "X-Teacher-Token: $TEACHER_TOKEN" "http://localhost:8000/api/teacher/session/$SESSION_ID/segments" | jq '.segments | length')
    log "Segments generated: $SEGMENTS"
    
    # Generate summary
    log "Generating summary..."
    curl -s -X POST "http://localhost:8000/api/teacher/session/$SESSION_ID/summary" \
        -H "Content-Type: application/json" \
        -H "X-Teacher-Token: $TEACHER_TOKEN" > /dev/null
    sleep 2
    
    # Generate quiz
    log "Generating quiz..."
    curl -s -X POST "http://localhost:8000/api/teacher/session/$SESSION_ID/quiz" \
        -H "Content-Type: application/json" \
        -H "X-Teacher-Token: $TEACHER_TOKEN" \
        -d '{"count": 5, "include_short": true}' > /dev/null
    sleep 2
    
    # Approve materials
    log "Approving summary and quiz..."
    curl -s -X PATCH "http://localhost:8000/api/teacher/session/$SESSION_ID/materials/summary" \
        -H "Content-Type: application/json" \
        -H "X-Teacher-Token: $TEACHER_TOKEN" \
        -d '{"status": "approved"}' > /dev/null
    curl -s -X PATCH "http://localhost:8000/api/teacher/session/$SESSION_ID/materials/quiz" \
        -H "Content-Type: application/json" \
        -H "X-Teacher-Token: $TEACHER_TOKEN" \
        -d '{"status": "approved"}' > /dev/null
    
    log "Demo materials ready!"
    log "Teacher console: http://localhost:8000/teacher"
    log "Student join: $JOIN_URL (code: $JOIN_CODE)"
    
    # Keep server running for manual testing
    log "Server running. Press Ctrl+C to stop."
    wait $SERVER_PID
}

# Cleanup on exit
cleanup() {
    log "Cleaning up..."
    kill $SERVER_PID 2>/dev/null || true
}

# Main
main() {
    echo "=========================================="
    echo "  OfflineGuru Airplane-Mode Demo"
    echo "=========================================="
    
    check_prereqs
    verify_offline
    
    trap cleanup EXIT INT TERM
    start_server
    run_demo
}

# Check for jq
if ! command -v jq &> /dev/null; then
    error "jq is required but not installed. Install with: apt-get install jq"
    exit 1
fi

main "$@"