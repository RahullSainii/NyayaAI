from dataclasses import dataclass


@dataclass
class UserRecord:
    id: int | None
    name: str
    email: str
    password_hash: str
    created_at: str | None = None


@dataclass
class DocumentRecord:
    id: int | None
    filename: str
    file_path: str
    law_type: str | None = None
    uploaded_at: str | None = None
    status: str = "pending"


@dataclass
class ChunkRecord:
    id: int | None
    document_id: int
    section_number: str | None
    page_number: int | None
    chunk_text: str
    qdrant_point_id: str | None = None
    created_at: str | None = None


@dataclass
class ChatSessionRecord:
    id: int | None
    user_id: int
    title: str = ""
    created_at: str | None = None


@dataclass
class ChatMessageRecord:
    id: int | None
    session_id: int
    role: str
    content: str
    citations_json: str | None = None
    created_at: str | None = None
