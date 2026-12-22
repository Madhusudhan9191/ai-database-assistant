import { useEffect, useRef, useState } from "react";

/**
 * Mic button: uses the browser's built-in Web Speech API (SpeechRecognition)
 * for speech-to-text — completely free, no backend call, no API keys.
 *
 * Falls back to a clear error message on unsupported browsers (Firefox without
 * the flag, Safari < 14.1, etc.).
 *
 * Non-streaming by design: recognition fires once per click-to-stop, matching
 * the same contract as the previous MediaRecorder-based implementation so
 * callers (parent components) need zero changes.
 */

const SpeechRecognition =
    window.SpeechRecognition || window.webkitSpeechRecognition;

function VoiceInput({ onResult, disabled }) {
    const [status, setStatus] = useState("idle"); // idle | recording | error
    const [errorMsg, setErrorMsg] = useState("");
    const recognitionRef = useRef(null);

    // Check browser support once on mount
    const isSupported = Boolean(SpeechRecognition);

    useEffect(() => {
        return () => {
            // Clean up recognition on unmount
            recognitionRef.current?.abort();
        };
    }, []);

    const startRecording = () => {
        if (!isSupported) {
            setErrorMsg("Speech recognition is not supported in this browser. Try Chrome or Edge.");
            setStatus("error");
            return;
        }

        setErrorMsg("");

        const recognition = new SpeechRecognition();
        recognition.lang = "en-US";
        recognition.interimResults = false; // only final results
        recognition.maxAlternatives = 1;
        recognition.continuous = false;

        recognition.onstart = () => {
            setStatus("recording");
        };

        recognition.onresult = (event) => {
            const transcript = event.results[0]?.[0]?.transcript?.trim();
            setStatus("idle");
            if (transcript) {
                onResult(transcript);
            }
        };

        recognition.onerror = (event) => {
            console.error("SpeechRecognition error:", event.error);
            const messages = {
                "not-allowed": "Microphone access denied. Please allow microphone permissions.",
                "no-speech": "No speech detected. Please try again.",
                "network": "Network error during recognition. Please check your connection.",
                "audio-capture": "No microphone found or microphone is unavailable.",
                "aborted": null, // user-triggered stop, not an error
            };
            const msg = messages[event.error];
            if (msg !== null) {
                setErrorMsg(msg ?? `Recognition error: ${event.error}`);
                setStatus("error");
            } else {
                setStatus("idle");
            }
        };

        recognition.onend = () => {
            // If still showing "recording", recognition ended on its own
            setStatus((prev) => (prev === "recording" ? "idle" : prev));
        };

        recognitionRef.current = recognition;
        recognition.start();
    };

    const stopRecording = () => {
        recognitionRef.current?.stop();
        setStatus("idle");
    };

    const handleClick = () => {
        if (disabled) return;
        if (status === "recording") {
            stopRecording();
        } else if (status === "idle" || status === "error") {
            startRecording();
        }
    };

    const label =
        status === "recording" ? "⏹" : "🎤";

    const title =
        status === "recording"
            ? "Stop recording"
            : errorMsg || (isSupported ? "Ask by voice" : "Voice not supported in this browser");

    return (
        <button
            type="button"
            className={`voice-input-btn voice-status-${status}`}
            onClick={handleClick}
            disabled={disabled || !isSupported}
            title={title}
        >
            {label}
        </button>
    );
}

/**
 * Speaks the given text using the browser's built-in Web Speech Synthesis API.
 * Completely free — no backend call, no API keys needed.
 *
 * Returns the SpeechSynthesisUtterance so callers can cancel with
 * window.speechSynthesis.cancel() if needed.
 */
/**
 * Picks the best English voice from the available list.
 * Chrome loads voices asynchronously, so we may need to wait for the
 * voiceschanged event before the list is populated.
 */
function _pickVoice() {
    const voices = window.speechSynthesis.getVoices();
    return voices.find(
        (v) =>
            v.lang.startsWith("en") &&
            (v.name.includes("Female") ||
                v.name.includes("Zira") ||
                v.name.includes("Samantha") ||
                v.name.includes("Google US English"))
    ) || null;
}

export function speakText(_token, text) {
    return new Promise((resolve, reject) => {
        if (!window.speechSynthesis) {
            reject(new Error("Speech synthesis is not supported in this browser."));
            return;
        }

        // Cancel any currently playing speech first
        window.speechSynthesis.cancel();

        const speak = () => {
            const utterance = new SpeechSynthesisUtterance(text);
            utterance.lang = "en-US";
            utterance.rate = 1.0;
            utterance.pitch = 1.0;
            utterance.volume = 1.0;

            const preferred = _pickVoice();
            if (preferred) utterance.voice = preferred;

            // Resolve only when speech is fully done — so `await speakText()` waits
            // for the utterance to finish before the caller clears the speaking state.
            utterance.onend = () => resolve(utterance);
            utterance.onerror = (e) => reject(new Error(`Speech synthesis error: ${e.error}`));

            window.speechSynthesis.speak(utterance);
        };

        const voices = window.speechSynthesis.getVoices();
        if (voices.length > 0) {
            // Voices already loaded (Firefox, Edge, or subsequent Chrome calls)
            speak();
        } else {
            // Chrome loads voices asynchronously on first call
            window.speechSynthesis.onvoiceschanged = () => {
                window.speechSynthesis.onvoiceschanged = null;
                speak();
            };
        }
    });
}

export default VoiceInput;
