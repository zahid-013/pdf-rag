import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st
from dotenv import load_dotenv
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate, ChatPromptTemplate
from langchain_huggingface import ChatHuggingFace, HuggingFaceEndpoint
from langchain_huggingface.embeddings import HuggingFaceEmbeddings
from langchain_community.document_loaders import PyPDFLoader
from langchain_community.vectorstores import FAISS
from langchain_text_splitters import RecursiveCharacterTextSplitter

from study_config import EMBEDDINGS_MODEL
from study_db import StudyDB

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
TEMP_DIR = BASE_DIR / "temp"
PDF_STORAGE = TEMP_DIR / "pdfs"
INDEX_STORAGE = TEMP_DIR / "pdf_memory"
PDF_STORAGE.mkdir(parents=True, exist_ok=True)
INDEX_STORAGE.mkdir(parents=True, exist_ok=True)


db = StudyDB()


def _get_file_hash(file_bytes: bytes) -> str:
    return hashlib.sha1(file_bytes).hexdigest()


def _load_embeddings() -> HuggingFaceEmbeddings:
    return HuggingFaceEmbeddings(model_name=EMBEDDINGS_MODEL)


def _get_index_dir(file_hash: str) -> Path:
    return INDEX_STORAGE / file_hash


def _load_or_build_index(pdf_path: Path, docs):
    file_hash = _get_file_hash(pdf_path.read_bytes())
    index_dir = _get_index_dir(file_hash)

    if index_dir.exists() and any(index_dir.iterdir()):
        return FAISS.load_local(str(index_dir), _load_embeddings()), file_hash

    index_dir.mkdir(parents=True, exist_ok=True)
    text_splitter = RecursiveCharacterTextSplitter(chunk_size=1500, chunk_overlap=300)
    splits = text_splitter.split_documents(docs)
    vector_store = FAISS.from_documents(splits, _load_embeddings())
    vector_store.save_local(str(index_dir))
    return vector_store, file_hash


llm = HuggingFaceEndpoint(
    repo_id='meta-llama/Llama-3.3-70B-Instruct',
    task='text-generation',
    temperature=0.5
)

model = ChatHuggingFace(llm=llm)

# Set page config
st.set_page_config(page_title="Smart PDF Reader", page_icon="📄")

# Initialize session state
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "docs_loaded" not in st.session_state:
    st.session_state.docs_loaded = False
if "pdf_index" not in st.session_state:
    st.session_state.pdf_index = None
if "pdf_file_hash" not in st.session_state:
    st.session_state.pdf_file_hash = None
if "pdf_filename" not in st.session_state:
    st.session_state.pdf_filename = None
if "summary" not in st.session_state:
    st.session_state.summary = None

# Sidebar for actions
with st.sidebar:
    st.title("📄 Smart PDF Reader")
    uploaded_file = st.file_uploader("Drop your PDF here", type=["pdf"])

    if uploaded_file is not None:
        if st.button("Load PDF"):
            with st.spinner("Loading PDF and building memory..."):
                try:
                    file_bytes = uploaded_file.getbuffer()
                    file_hash = _get_file_hash(file_bytes)
                    pdf_path = PDF_STORAGE / f"{file_hash}.pdf"
                    pdf_path.write_bytes(file_bytes)

                    if st.session_state.pdf_file_hash != file_hash:
                        st.session_state.chat_history = []
                        st.session_state.summary = None

                    st.session_state.pdf_file_hash = file_hash
                    st.session_state.pdf_filename = uploaded_file.name

                    index_dir = _get_index_dir(file_hash)
                    if index_dir.exists() and any(index_dir.iterdir()):
                        vector_store = FAISS.load_local(str(index_dir), _load_embeddings())
                    else:
                        loader = PyPDFLoader(str(pdf_path))
                        docs = loader.load()
                        vector_store, _ = _load_or_build_index(pdf_path, docs)

                    st.session_state.pdf_index = vector_store
                    st.session_state.docs_loaded = True
                    db.add_upload(
                        "pdf",
                        uploaded_file.name,
                        str(pdf_path),
                        metadata={"file_hash": file_hash, "index_dir": str(index_dir)},
                    )
                    st.success("✅ PDF loaded and memorized successfully!")
                except Exception as e:
                    st.error(f"❌ Error loading PDF: {str(e)[:200]}")

    if st.session_state.docs_loaded:
        if st.button("Clear Chat"):
            st.session_state.chat_history = []
            st.session_state.summary = None
            st.rerun()

        if st.button("Summarize PDF"):
            with st.spinner("Summarizing document from memory..."):
                try:
                    docs = st.session_state.pdf_index.similarity_search("Summarize the document", k=20)
                    context_text = "\n\n".join(doc.page_content for doc in docs)

                    summary_template = PromptTemplate.from_template(
                        """Provide a concise summary of the following document.

Document: {context}

Summary:"""
                    )

                    chain = summary_template | model | StrOutputParser()
                    summary = chain.invoke({"context": context_text[:5000]})
                    st.session_state.summary = summary
                except Exception as e:
                    st.error(f"❌ Error summarizing PDF: {str(e)[:200]}")

if not st.session_state.docs_loaded:
    st.info("Please upload a PDF file from the sidebar to get started.")
else:
    # Show summary if available
    if st.session_state.summary:
        with st.expander("📝 Document Summary", expanded=True):
            st.write(st.session_state.summary)
    
    # Chat interface
    st.subheader("💬 Chat about your PDF")
    
    # Display chat history
    for role, message in st.session_state.chat_history:
        with st.chat_message(role):
            st.markdown(message)
    
    # Chat input
    if prompt := st.chat_input("Ask a question about the PDF..."):
        # Add user message to history
        st.session_state.chat_history.append(("user", prompt))
        with st.chat_message("user"):
            st.markdown(prompt)
        
        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                try:
                    docs = st.session_state.pdf_index.similarity_search(prompt, k=5)
                    context_text = "\n\n".join(doc.page_content for doc in docs)

                    chat_template = ChatPromptTemplate.from_template(
                        """You are a helpful assistant. Answer the question based on the provided context.

Context: {context}

Chat History: {history}

Question: {question}

Answer:"""
                    )

                    history_text = "\n".join(
                        [f"User: {m}" if r == "user" else f"Assistant: {m}" 
                         for r, m in st.session_state.chat_history[-5:]]
                    )

                    chain = chat_template | model | StrOutputParser()

                    response = chain.invoke({
                        "context": context_text,
                        "history": history_text,
                        "question": prompt
                    })

                    st.markdown(response)
                    st.session_state.chat_history.append(("assistant", response))
                except Exception as e:
                    st.error(f"❌ Error: {str(e)[:200]}")
                    