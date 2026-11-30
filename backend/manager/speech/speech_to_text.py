import io
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

from faster_whisper import WhisperModel


class STTManager:
    """
    Manager per la trascrizione vocale (Speech-to-Text) basata su faster-whisper.
    Mantiene un'istanza del modello persistente per evitare ricaricamenti.
    """

    def __init__(
        self,
        model_size: str = "medium",
        device: str = "cpu",
        compute_type: str = "int8",
        cpu_threads: int = 4,
        initial_prompt: Optional[str] = None,
    ):
        
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self.initial_prompt = initial_prompt
        self._model = None
        self._error: Optional[str] = None
        self._ready = threading.Event()
        self.language: Optional[str] = None

        print(
            f"STTManager inizializzato (model={model_size}, device={device}, "
            f"compute_type={compute_type}, cpu_threads={cpu_threads})"
        )
        if initial_prompt:
            print(f"Initial prompt di default impostato ({len(initial_prompt)} caratteri)")

    def warm_up(self) -> None:
        """
        Carica il modello in memoria. Blocca finché il modello non è pronto.
        Utile da chiamare in un thread separato all'avvio del server.
        """
        if self._model is not None:
            print("warm_up() chiamato ma il modello è già caricato: skip.")
            return

        print(f"Avvio caricamento modello STT '{self.model_size}' su {self.device}...")
        start = time.perf_counter()

        try:
            self._model = WhisperModel(
                self.model_size,
                device=self.device,
                compute_type=self.compute_type,
                cpu_threads=self.cpu_threads,
                
            )
        except Exception as error:
            self._error = f"{type(error).__name__}: {error}"
            print("Caricamento modello STT non riuscito.")
            return

        elapsed = time.perf_counter() - start
        self._error = None
        self._ready.set()
        print(f"Modello STT '{self.model_size}' caricato e pronto in {elapsed:.2f} s.")

    @property
    def state(self) -> str:
        """'error', 'ready' oppure 'loading'."""
        if self._error:
            return "error"
        return "ready" if self._ready.is_set() else "loading"

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def is_ready(self) -> bool:
        """True se il modello è caricato e pronto per la trascrizione."""
        return self._ready.is_set()

    def transcribe(
        self,
        audio_bytes: bytes,
        language: Optional[str] = None,
        beam_size: int = 6,
        vad_filter: bool = True,
        initial_prompt: Optional[str] = None,
    ) -> dict:
        """
        Trascrive l'audio e restituisce il testo con metadati.
        """
        if not self.is_ready:
            print(f"transcribe() chiamato prima che il modello sia pronto (state={self.state}).")
            raise RuntimeError("Modello STT non ancora pronto. Chiamare warm_up() prima.")

        audio_size = len(audio_bytes)
        print(
            f"Richiesta trascrizione: {audio_size} byte, language={language or 'auto'}, "
            f"beam_size={beam_size}, vad_filter={vad_filter}"
        )

        audio_file = io.BytesIO(audio_bytes)

        transcribe_kwargs = {
            "language": language,
            "beam_size": beam_size,
            "vad_filter": vad_filter,
        }

        prompt = initial_prompt or self.initial_prompt
        if prompt:
            transcribe_kwargs["initial_prompt"] = prompt
            print(f"Uso initial_prompt ({len(prompt)} caratteri) per la trascrizione.")

        start = time.perf_counter()
        try:
            segments, info = self._model.transcribe(audio_file, **transcribe_kwargs)
            print(
                f"Lingua rilevata: {info.language} (probabilità {info.language_probability:.3f}), "
                f"durata audio {info.duration:.2f} s"
            )
        except Exception:
            print("Errore durante la chiamata a model.transcribe().")
            raise

        # I segmenti sono un generatore: li materializziamo
        segment_list = []
        text_parts = []
        try:
            for i, seg in enumerate(segments, start=1):
                segment_list.append({
                    "start": seg.start,
                    "end": seg.end,
                    "text": seg.text.strip(),
                })
                text_parts.append(seg.text.strip())
                print(
                    f"Segmento %d [%.2f-%.2f s]: %r",
                    i, seg.start, seg.end, seg.text.strip(),
                )
        except Exception:
            print(f"Errore durante la lettura dei segmenti (segmento {len(segment_list) + 1}).")
            raise

        elapsed = time.perf_counter() - start
        full_text = " ".join(text_parts).strip()
        print(
            f"Trascrizione completata: {len(segment_list)} segmenti, {len(full_text)} caratteri, "
            f"{elapsed:.2f} s (audio {info.duration:.2f} s, "
            f"RTF {(elapsed / info.duration) if info.duration else 0.0:.2f})."
        )

        return {
            "text": full_text,
            "language": info.language,
            "language_probability": info.language_probability,
            "segments": segment_list,
        }

    def transcribe_to_text(
        self,
        audio_bytes: bytes,
        language: Optional[str] = None,
    ) -> str:
        """
        Versione semplificata: restituisce solo il testo trascritto.
        """
        result = self.transcribe(audio_bytes, language=language)
        return result["text"]

    def close(self) -> None:
        """Rilascia le risorse del modello."""
        if self._model is None:
            print("close() chiamato senza modello caricato.")
        else:
            print(f"Rilascio modello STT '{self.model_size}'.")
        self._model = None
        self._ready.clear()