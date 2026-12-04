from datetime import date
from html import escape
import sys
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agents.controller import (
    approve_request,
    execute_approved_request,
    prepare_request,
    reject_request,
)
from app.agents.task_date_parser import get_current_datetime, parse_stored_date
from app.document_analyzer import analyze_document, prepare_document_action_tasks
from app.task_manager import create_tasks_table, get_tasks
from app.tools.task_tools import create_task_tool
from app.utils.pdf_reader import extract_pdf_details

st.set_page_config(
    page_title="LifeAdmin AI",
    page_icon="L",
    layout="wide",
    initial_sidebar_state="expanded",
)

# -------------------- Google authentication --------------------

if not st.user.is_logged_in:
    st.title("Welcome to LifeAdmin AI")
    st.write("Sign in with Google to securely access your personal tasks and documents.")
    st.button(
        "Continue with Google",
        on_click=st.login,
        args=("google",),
        type="primary",
        use_container_width=True,
    )
    st.stop()

# Use Google's stable account identifier to isolate each user's tasks.
user_subject = st.user.get("sub")
if not user_subject:
    st.error(
        "Google did not provide a user identifier. "
        "Please sign out and sign in again."
    )
    st.stop()

session_id = f"google:{user_subject}"

db_init_error = None
try:
    create_tasks_table()
except Exception as exc:
    db_init_error = str(exc)

# -------------------- Session state --------------------

defaults = {
    "prepared_request": None,
    "agent_result": None,
    "chat_history": [],
    "last_task_id": None,
    "last_task_title": None,
    "document_analysis": None,
    "document_name": None,
    "document_text": None,
    "document_meta": None,
    "document_task_proposals": None,
    "document_skipped_duplicates": [],
    "navigation_page": "Overview",
    "pending_selection": None,
    "queued_prompt": None,
}

for key, value in defaults.items():
    if key not in st.session_state:
        st.session_state[key] = value


# -------------------- Navigation callbacks --------------------

def navigate_to(page_name: str):
    """Set the requested page before the next script run."""
    allowed_pages = ["Overview", "AI Assistant", "Documents", "My Tasks"]
    if page_name in allowed_pages:
        st.session_state["navigation_page"] = page_name


# -------------------- Helpers --------------------

def _unpack_task(row) -> dict:
    today = get_current_datetime().date()
    task_id = row[0]
    title = row[1]
    due_date = row[2] if len(row) > 2 else None
    priority = (row[3] if len(row) > 3 else None) or "Medium"
    status = (row[4] if len(row) > 4 else None) or "Pending"
    due_time = row[5] if len(row) > 5 else None
    category = row[6] if len(row) > 6 else None
    notes = row[7] if len(row) > 7 else None
    priority_source = (row[8] if len(row) > 8 else None) or "user"

    parsed = parse_stored_date(due_date)
    days_left = (parsed - today).days if parsed is not None else None

    if str(status).lower() != "pending":
        urgency = "Completed"
    elif days_left is None:
        urgency = "No deadline"
    elif days_left < 0:
        urgency = "Overdue"
    elif days_left == 0:
        urgency = "Due Today"
    elif days_left <= 7:
        urgency = "Due Soon"
    elif days_left <= 30:
        urgency = "Upcoming"
    else:
        urgency = "Later"

    return {
        "id": task_id,
        "title": title,
        "due_date": due_date,
        "due_time": due_time,
        "priority": priority,
        "status": status,
        "category": category,
        "notes": notes,
        "priority_source": priority_source,
        "days_left": days_left,
        "urgency": urgency,
    }


def _badge_html(label: str, kind: str) -> str:
    styles = {
        "Overdue": ("#fee2e2", "#991b1b"),
        "Due Today": ("#ffedd5", "#9a3412"),
        "Due Soon": ("#fef3c7", "#92400e"),
        "Upcoming": ("#e0e7ff", "#3730a3"),
        "Later": ("#f1f5f9", "#475569"),
        "No deadline": ("#f3f4f6", "#6b7280"),
        "Completed": ("#dcfce7", "#166534"),
        "High": ("#fee2e2", "#991b1b"),
        "Medium": ("#fef3c7", "#92400e"),
        "Low": ("#e0f2fe", "#075985"),
        "Category": ("#ede9fe", "#5b21b6"),
    }
    bg, fg = styles.get(kind, ("#f1f5f9", "#334155"))
    return (
        f'<span style="display:inline-block;padding:3px 10px;border-radius:999px;'
        f'font-size:12px;font-weight:600;background:{bg};color:{fg};margin-right:6px;">'
        f"{escape(label)}</span>"
    )


def _render_task_card(task: dict):
    with st.container(border=True):
        badges = _badge_html(task["urgency"], task["urgency"]) + _badge_html(
            f"{task['priority']} Priority", task["priority"]
        )
        if task.get("category"):
            badges += _badge_html(task["category"], "Category")

        st.markdown(
            f'<div style="display:flex;justify-content:space-between;align-items:flex-start;'
            f'flex-wrap:wrap;gap:8px;margin-bottom:6px;">'
            f'<div class="task-name">{escape(str(task["title"]))}</div>'
            f"<div>{badges}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

        due_display = task["due_date"] or "Not set"
        if task.get("due_time"):
            due_display = f"{due_display} at {task['due_time']}"

        c1, c2, c3 = st.columns(3)
        c1.caption(f"Due: {due_display}")
        c2.caption(f"Status: {task['status']}")
        c3.caption(f"Task ID: {task['id']}")

        if task.get("notes"):
            st.caption(f"Notes: {task['notes']}")


def _process_assistant_input(user_text: str, chosen_task_id: int | None = None):
    """Run LangGraph preparation with conversational context and update session state."""
    result = prepare_request(
        user_text,
        session_id=session_id,
        chosen_task_id=chosen_task_id,
        conversation_history=st.session_state.chat_history,
        last_task_id=st.session_state.last_task_id,
        last_task_title=st.session_state.last_task_title,
    )
    st.session_state.prepared_request = result
    st.session_state.agent_result = None

    if chosen_task_id is None:
        st.session_state.chat_history.append({"role": "user", "content": user_text})

    assistant_reply = result.get("response") or "Done."
    if result.get("plan") and result.get("approval_required"):
        plan_bullets = "\n".join(f"- {step}" for step in result["plan"])
        assistant_reply = f"{assistant_reply}\n\n**Proposed Plan:**\n{plan_bullets}"

    st.session_state.chat_history.append({"role": "assistant", "content": assistant_reply})

    if result.get("selected_task_id"):
        st.session_state.last_task_id = result["selected_task_id"]
        st.session_state.last_task_title = (result.get("selected_task") or {}).get("title")

    if result.get("clarification_required") and result.get("candidate_tasks"):
        st.session_state.pending_selection = {
            "original_request": user_text,
            "candidate_tasks": result["candidate_tasks"],
        }
    else:
        st.session_state.pending_selection = None


# -------------------- Styling --------------------

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {
        font-family: 'DM Sans', sans-serif;
        font-size: 16px;
    }

    .stApp {
        background: #f6f7fb;
    }

    .block-container {
        max-width: 1460px;
        padding: 1rem 2rem 2.5rem;
    }

    [data-testid="stSidebar"] {
        background: #111827;
    }

    [data-testid="stSidebar"] * {
        color: #f3f4f6;
    }

    .brand {
        font-size: 28px;
        font-weight: 700;
        color: white;
        padding: 12px 0 4px;
    }

    .brand span {
        color: #a5b4fc;
    }

    .sidebar-caption {
        font-size: 12px;
        letter-spacing: 0.8px;
        color: #9ca3af !important;
        margin-bottom: 24px;
    }

    .eyebrow {
        color: #6366f1;
        font-weight: 700;
        font-size: 12px;
        letter-spacing: 1.5px;
        text-transform: uppercase;
    }

    .hero-title {
        color: #111827;
        font-size: clamp(30px, 3vw, 44px);
        font-weight: 700;
        line-height: 1.15;
        margin: 8px 0 10px;
    }

    .hero-subtitle {
        color: #64748b;
        font-size: 16px;
        line-height: 1.65;
        max-width: 820px;
    }

    div[data-testid="stMetric"] {
        background: white;
        border: 1px solid #e5e7eb;
        padding: 18px 20px;
        border-radius: 14px;
    }

    div[data-testid="stForm"] {
        background: white;
        border: 1px solid #e5e7eb;
        padding: 20px;
        border-radius: 16px;
    }

    div.stButton > button,
    div[data-testid="stFormSubmitButton"] > button {
        border-radius: 10px;
        font-size: 14px;
        font-weight: 600;
        min-height: 42px;
    }

    .task-name {
        color: #111827;
        font-size: 17px;
        font-weight: 700;
        overflow-wrap: anywhere;
    }

    .footer {
        color: #94a3b8;
        font-size: 13px;
        text-align: center;
        padding: 28px 0 12px;
    }

    #MainMenu, footer {
        visibility: hidden;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# -------------------- Sidebar --------------------

with st.sidebar:
    st.markdown('<div class="brand">LifeAdmin<span>.</span></div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="sidebar-caption">AGENTIC PERSONAL ADMIN ASSISTANT</div>',
        unsafe_allow_html=True,
    )

    navigation_options = [
        "Overview",
        "AI Assistant",
        "Documents",
        "My Tasks",
    ]

    current_page = st.session_state.get("navigation_page", "Overview")
    if current_page not in navigation_options:
        current_page = "Overview"

    page = st.radio(
        "NAVIGATION",
        navigation_options,
        index=navigation_options.index(current_page),
    )
    st.session_state["navigation_page"] = page

    st.divider()
    st.caption(f"Signed in as {st.user.get('email', 'Google user')}")

    if st.button("Sign out", use_container_width=True, key="sign_out_button"):
        st.logout()

    st.caption("Human-in-the-loop · Session isolated")


# -------------------- Shared data --------------------

task_load_error = db_init_error
raw_tasks = []
if not task_load_error:
    try:
        raw_tasks = get_tasks(session_id=session_id)
    except Exception as exc:
        task_load_error = str(exc)

all_tasks = [_unpack_task(row) for row in raw_tasks]
pending_tasks = [t for t in all_tasks if str(t["status"]).lower() == "pending"]
completed_tasks = [t for t in all_tasks if str(t["status"]).lower() == "completed"]
overdue_tasks = [t for t in pending_tasks if t["urgency"] == "Overdue"]
due_today_tasks = [t for t in pending_tasks if t["urgency"] == "Due Today"]
high_priority_pending = [t for t in pending_tasks if t["priority"] == "High"]

today_label = get_current_datetime().strftime("%A, %d %B %Y")

st.markdown('<div class="eyebrow">YOUR DAY, SIMPLIFIED</div>', unsafe_allow_html=True)

if page == "Overview":
    st.markdown('<div class="hero-title">Make room for what matters.</div>', unsafe_allow_html=True)
    st.markdown(
        f'<div class="hero-subtitle">Today is {escape(today_label)}. '
        "Track deadlines, analyze PDFs, and approve every AI action before anything changes.</div>",
        unsafe_allow_html=True,
    )
elif page == "AI Assistant":
    st.markdown('<div class="hero-title">Your personal AI assistant.</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="hero-subtitle">Speak in everyday English. '
        "The assistant extracts details, suggests priorities, and waits for your approval.</div>",
        unsafe_allow_html=True,
    )
elif page == "Documents":
    st.markdown('<div class="hero-title">Document Intelligence.</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="hero-subtitle">Upload PDFs to extract verified dates, amounts, '
        "and action items — then convert them into approved tasks.</div>",
        unsafe_allow_html=True,
    )
else:
    st.markdown('<div class="hero-title">Everything on your plate.</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="hero-subtitle">Filter by status, urgency, priority, or category.</div>',
        unsafe_allow_html=True,
    )

st.write("")

if task_load_error:
    st.error(f"Database connection issue: {task_load_error}")


# -------------------- Overview --------------------

if page == "Overview":
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Total tasks", len(all_tasks))
    m2.metric("Pending", len(pending_tasks))
    m3.metric("Completed", len(completed_tasks))
    m4.metric("Overdue", len(overdue_tasks))
    m5.metric("Due today", len(due_today_tasks))
    m6.metric("High priority", len(high_priority_pending))

    st.write("")
    c1, c2 = st.columns(2)

    with c1:
        with st.container(border=True):
            st.subheader("AI Assistant")
            st.write("Manage tasks in natural language with human-in-the-loop approval.")
            st.button(
                "Open AI Assistant",
                type="primary",
                use_container_width=True,
                on_click=navigate_to,
                args=("AI Assistant",),
                key="open_assistant_button",
            )

    with c2:
        with st.container(border=True):
            st.subheader("Document Intelligence")
            st.write("Extract dates, amounts, and turn document actions into tasks.")
            st.button(
                "Analyze a PDF",
                use_container_width=True,
                on_click=navigate_to,
                args=("Documents",),
                key="open_documents_button",
            )

    st.write("")
    st.markdown("### Priority focus — next up")

    if pending_tasks:
        for task in pending_tasks[:5]:
            _render_task_card(task)
    else:
        st.info("You're all caught up! Use the AI Assistant or Documents page to add new tasks.")


# -------------------- AI Assistant --------------------

elif page == "AI Assistant":
    top_left, top_right = st.columns([4, 1])
    with top_left:
        st.caption(
            "Examples: 'I have a meeting with my professor next Wednesday at 11 AM' · "
            "'Show me everything overdue' · 'What should I do first?'"
        )
    with top_right:
        if st.button("New conversation", use_container_width=True):
            st.session_state.chat_history = []
            st.session_state.prepared_request = None
            st.session_state.pending_selection = None
            st.session_state.last_task_id = None
            st.session_state.last_task_title = None
            st.rerun()

    # Quick-start suggestion buttons when chat is empty
    if not st.session_state.chat_history:
        q1, q2, q3 = st.columns(3)
        if q1.button("What should I do first?", use_container_width=True):
            st.session_state.queued_prompt = "What should I do first?"
            st.rerun()
        if q2.button("Show overdue tasks", use_container_width=True):
            st.session_state.queued_prompt = "Show me everything overdue."
            st.rerun()
        if q3.button("What is due this week?", use_container_width=True):
            st.session_state.queued_prompt = "What are the things I need to finish this week?"
            st.rerun()

    # Render conversation history
    for message in st.session_state.chat_history:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])

    # Handle queued quick button prompt
    if st.session_state.queued_prompt:
        queued = st.session_state.queued_prompt
        st.session_state.queued_prompt = None
        try:
            with st.spinner("Thinking..."):
                _process_assistant_input(queued)
            st.rerun()
        except Exception as exc:
            st.error(f"The assistant couldn't prepare this request: {exc}")

    pending_selection = st.session_state.pending_selection
    candidates = pending_selection.get("candidate_tasks", []) if pending_selection else []

    if pending_selection and candidates:
        with st.container(border=True):
            st.info(
                "Multiple tasks matched. Select the exact task below so no wrong task is modified:"
            )
            for idx, task in enumerate(candidates, start=1):
                label = (
                    f"{idx}. {task.get('title', 'Untitled')} "
                    f"({task.get('status', 'Pending')} · Due: {task.get('due_date') or 'Not set'})"
                )
                if st.button(label, key=f"candidate_btn_{task.get('id')}_{idx}", use_container_width=True):
                    try:
                        with st.spinner("Preparing selected task..."):
                            _process_assistant_input(
                                pending_selection["original_request"],
                                chosen_task_id=int(task["id"]),
                            )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not select task: {exc}")

    prompt = st.chat_input("Tell LifeAdmin what you need to do, update, or check...")
    if prompt and prompt.strip():
        try:
            with st.spinner("Understanding your request..."):
                if pending_selection and candidates and prompt.strip().isdigit():
                    choice = int(prompt.strip())
                    if 1 <= choice <= len(candidates):
                        chosen = candidates[choice - 1]
                        _process_assistant_input(
                            pending_selection["original_request"],
                            chosen_task_id=int(chosen["id"]),
                        )
                    else:
                        st.warning(f"Please choose a number between 1 and {len(candidates)}.")
                else:
                    _process_assistant_input(prompt.strip())
            st.rerun()
        except Exception as exc:
            st.error(f"The assistant couldn't prepare this request: {exc}")

    # Approval Gate Panel
    result = st.session_state.prepared_request
    if result:
        if result.get("session_id") != session_id:
            st.session_state.prepared_request = None
            st.session_state.pending_selection = None
            st.warning("Session mismatch. Please prepare your request again.")
            st.stop()

        if result.get("approval_required"):
            st.write("")
            with st.container(border=True):
                st.subheader("Approval Required — Review Action Plan")

                m1, m2, m3 = st.columns(3)
                m1.metric("Action", str(result.get("intent", "")).replace("_", " ").title())
                m2.metric("Approval needed", "Yes")
                m3.metric("Status", "Awaiting your decision")

                for idx, step in enumerate(result.get("plan") or [], start=1):
                    st.markdown(f"**{idx}.** {step}")

                # Allow user to override AI-suggested/default priority before approving create_task
                if result.get("intent") == "create_task":
                    proposed = result.get("proposed_changes") or {}
                    current_prio = proposed.get("priority", "Medium")
                    prio_options = ["High", "Medium", "Low"]
                    selected_prio = st.selectbox(
                        "Priority (you can adjust before approving)",
                        prio_options,
                        index=prio_options.index(current_prio) if current_prio in prio_options else 1,
                        key="approval_priority_override",
                    )
                    if selected_prio != current_prio:
                        proposed["priority"] = selected_prio
                        proposed["priority_source"] = "user"
                        result["proposed_changes"] = proposed

                st.warning("Nothing will change in your database until you click Approve.")

                c1, c2 = st.columns(2)
                with c1:
                    if st.button(
                        "Approve and execute",
                        type="primary",
                        use_container_width=True,
                        key="approve_agent_action",
                    ):
                        try:
                            if result.get("session_id") != session_id:
                                st.error("Session mismatch. Prepare the request again.")
                                st.stop()

                            approved_state = approve_request(result)
                            executed_state = execute_approved_request(approved_state.__dict__)

                            st.session_state.agent_result = executed_state
                            st.session_state.prepared_request = executed_state.__dict__
                            st.session_state.pending_selection = None
                            if executed_state.last_task_id:
                                st.session_state.last_task_id = executed_state.last_task_id
                            if executed_state.last_task_title:
                                st.session_state.last_task_title = executed_state.last_task_title

                            st.session_state.chat_history.append(
                                {"role": "assistant", "content": f"✅ {executed_state.response}"}
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"The action could not be executed: {exc}")

                with c2:
                    if st.button(
                        "Reject action",
                        use_container_width=True,
                        key="reject_agent_action",
                    ):
                        try:
                            rejected_state = reject_request(result)
                            st.session_state.agent_result = rejected_state
                            st.session_state.prepared_request = rejected_state.__dict__
                            st.session_state.pending_selection = None
                            st.session_state.chat_history.append(
                                {"role": "assistant", "content": "Action rejected. No changes were made."}
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"The action could not be rejected: {exc}")


# -------------------- Documents --------------------

elif page == "Documents":
    st.markdown("### Upload & Analyze a PDF")

    uploaded_file = st.file_uploader("Choose a PDF document", type=["pdf"])

    if uploaded_file is not None:
        if st.button("Analyze document", type="primary"):
            try:
                with st.spinner("Extracting text and analyzing document..."):
                    pdf_info = extract_pdf_details(uploaded_file)
                    st.session_state.document_name = uploaded_file.name
                    st.session_state.document_text = pdf_info.text
                    st.session_state.document_meta = {
                        "page_count": pdf_info.page_count,
                        "file_size_bytes": pdf_info.file_size_bytes,
                        "total_images": pdf_info.total_images,
                        "status": pdf_info.status,
                    }
                    analysis = analyze_document(
                        pdf_info.text,
                        pages=pdf_info.pages,
                        filename=uploaded_file.name,
                        pdf_info=pdf_info,
                    )
                    st.session_state.document_analysis = analysis
                    st.session_state.document_task_proposals = None
                    st.session_state.document_skipped_duplicates = []
            except Exception as exc:
                st.error(f"Unable to analyze this PDF: {exc}")

    analysis = st.session_state.document_analysis
    meta = st.session_state.document_meta

    if st.session_state.document_name and meta:
        size_kb = (
            f"{meta['file_size_bytes'] / 1024:.1f} KB"
            if meta.get("file_size_bytes") is not None
            else "Unknown size"
        )
        st.caption(
            f"Document: **{st.session_state.document_name}** · "
            f"{meta.get('page_count', 0)} page(s) · {size_kb}"
        )

    if analysis:
        status = analysis.get("status")

        if status == "scanned_ocr_required":
            st.warning(
                analysis.get("error")
                or "This PDF appears to be scanned/image-only and requires OCR."
            )
        elif status in {"empty", "corrupted", "encrypted"}:
            st.error(analysis.get("error") or "The document could not be analyzed.")
        else:
            for warn in analysis.get("warnings") or []:
                st.info(warn)

            if analysis.get("ocr_used"):
                st.success("Scanned PDF text was recovered using Vision OCR.")

            d1, d2, d3, d4 = st.columns(4)
            d1.metric("Document type", analysis.get("document_type") or "General")
            d2.metric("Important dates", len(analysis.get("important_dates") or []))
            d3.metric("Action items", len(analysis.get("action_items") or []))
            d4.metric("Top priority", analysis.get("priority") or "Medium")

            tab_summary, tab_dates, tab_actions, tab_source = st.tabs(
                ["Summary & Entities", "Dates & Financials", "Action Items → Tasks", "Source Text"]
            )

            with tab_summary:
                with st.container(border=True):
                    st.markdown(f"#### {analysis.get('document_title') or 'Document Summary'}")
                    st.write(analysis.get("summary") or "No summary generated.")

                    entities = analysis.get("organizations_and_people") or []
                    if entities:
                        st.markdown("**Organizations & People**")
                        st.write(", ".join(entities))

                    instructions = analysis.get("important_instructions") or []
                    if instructions:
                        st.markdown("**Important Instructions**")
                        for instr in instructions:
                            st.markdown(f"- {instr}")

                    prio_stmts = analysis.get("priority_statements") or []
                    if prio_stmts:
                        st.markdown("**Priority / Urgency Statements**")
                        for stmt in prio_stmts:
                            st.markdown(f"- {stmt}")

            with tab_dates:
                dates_list = analysis.get("important_dates") or []
                st.markdown("#### Important Dates")
                if dates_list:
                    for item in dates_list:
                        uncertain_tag = " *(Uncertain)*" if item.get("is_uncertain") else ""
                        page_tag = f"Page {item['page']}" if item.get("page") else "Document"
                        with st.container(border=True):
                            st.markdown(f"**{item.get('date')}**{uncertain_tag} — {item.get('label')}")
                            st.caption(f"Source ({page_tag}): \"{item.get('source_quote')}\"")
                else:
                    st.info("No explicit dates were found in this document.")

                st.markdown("#### Financial Amounts")
                amounts_list = analysis.get("financial_amounts") or []
                if amounts_list:
                    for amt in amounts_list:
                        page_tag = f"Page {amt['page']}" if amt.get("page") else "Document"
                        with st.container(border=True):
                            st.markdown(f"**{amt.get('amount')}** — {amt.get('context')}")
                            st.caption(f"Source ({page_tag}): \"{amt.get('source_quote')}\"")
                else:
                    st.info("No financial amounts were found in this document.")

            with tab_actions:
                action_items = analysis.get("action_items") or []
                if not action_items:
                    st.info("No actionable items were extracted from this document.")
                else:
                    st.write("Select extracted action items to propose as tasks (approval required before saving):")
                    selected_indices = []
                    for idx, item in enumerate(action_items):
                        due_txt = item.get("due_date") or "No deadline"
                        if item.get("due_time"):
                            due_txt += f" at {item['due_time']}"
                        page_tag = f"Page {item['page']}" if item.get("page") else "Document"
                        uncertain_note = " · Date uncertain" if item.get("is_uncertain") else ""
                        label = f"**{item.get('title')}** (Due: {due_txt} · Suggested Priority: {item.get('priority', 'Medium')}{uncertain_note})"
                        if st.checkbox(label, value=True, key=f"doc_action_cb_{idx}"):
                            selected_indices.append(idx)
                        st.caption(f"Source ({page_tag}): \"{item.get('source_quote', '')}\"")

                    if st.button("Prepare selected items for approval", type="primary"):
                        chosen_items = [action_items[i] for i in selected_indices]
                        if not chosen_items:
                            st.warning("Select at least one action item first.")
                        else:
                            proposals, skipped = prepare_document_action_tasks(chosen_items, all_tasks)
                            st.session_state.document_task_proposals = proposals
                            st.session_state.document_skipped_duplicates = skipped

                    if st.session_state.document_skipped_duplicates:
                        st.info(
                            f"Skipped {len(st.session_state.document_skipped_duplicates)} duplicate item(s) "
                            "that already exist in your pending tasks."
                        )

                    proposals = st.session_state.document_task_proposals
                    if proposals:
                        with st.container(border=True):
                            st.subheader(f"Approve {len(proposals)} Proposed Task(s) from Document")
                            for idx, prop in enumerate(proposals, start=1):
                                st.markdown(
                                    f"**{idx}. {prop['title']}** — "
                                    f"Due: {prop.get('due_date') or 'Not set'} · "
                                    f"Priority: {prop.get('priority', 'Medium')}"
                                )
                            st.warning("Nothing will be saved until you approve.")
                            a1, a2 = st.columns(2)
                            with a1:
                                if st.button("Approve and save tasks", type="primary", use_container_width=True):
                                    saved_count = 0
                                    dup_count = 0
                                    try:
                                        for prop in proposals:
                                            created = create_task_tool(
                                                title=prop["title"],
                                                due_date=prop.get("due_date"),
                                                priority=prop.get("priority", "Medium"),
                                                session_id=session_id,
                                                due_time=prop.get("due_time"),
                                                category=prop.get("category"),
                                                notes=prop.get("notes"),
                                                priority_source=prop.get("priority_source", "ai_suggested"),
                                            )
                                            if created:
                                                saved_count += 1
                                            else:
                                                dup_count += 1
                                        st.session_state.document_task_proposals = None
                                        st.success(
                                            f"Saved {saved_count} task(s) to My Tasks."
                                            + (f" ({dup_count} duplicate skipped.)" if dup_count else "")
                                        )
                                        st.rerun()
                                    except Exception as exc:
                                        st.error(f"Could not save tasks: {exc}")
                            with a2:
                                if st.button("Cancel", use_container_width=True):
                                    st.session_state.document_task_proposals = None
                                    st.rerun()

            with tab_source:
                for p in analysis.get("source_pages") or []:
                    with st.expander(f"Page {p.get('page_number', 1)}", expanded=(p.get("page_number") == 1)):
                        st.text((p.get("text") or "")[:12000])


# -------------------- My Tasks --------------------

elif page == "My Tasks":
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Total", len(all_tasks))
    m2.metric("Pending", len(pending_tasks))
    m3.metric("Overdue", len(overdue_tasks))
    m4.metric("Completed", len(completed_tasks))

    f1, f2, f3, f4 = st.columns(4)
    search_query = f1.text_input("Search", placeholder="Filter by title or notes...")
    filter_status = f2.selectbox("Status", ["Pending", "All", "Completed"])
    filter_priority = f3.selectbox("Priority", ["All", "High", "Medium", "Low"])
    filter_urgency = f4.selectbox(
        "Deadline / Urgency",
        ["All", "Overdue", "Due Today", "Due Soon", "Upcoming", "No deadline"],
    )

    visible_tasks = list(all_tasks)
    if filter_status != "All":
        visible_tasks = [t for t in visible_tasks if str(t["status"]).lower() == filter_status.lower()]
    if filter_priority != "All":
        visible_tasks = [t for t in visible_tasks if str(t["priority"]).lower() == filter_priority.lower()]
    if filter_urgency != "All":
        visible_tasks = [t for t in visible_tasks if t["urgency"] == filter_urgency]
    if search_query.strip():
        q = search_query.strip().lower()
        visible_tasks = [
            t for t in visible_tasks
            if q in str(t["title"]).lower()
            or q in str(t.get("notes") or "").lower()
            or q in str(t.get("category") or "").lower()
        ]

    st.caption(f"Showing {len(visible_tasks)} of {len(all_tasks)} task(s)")

    if visible_tasks:
        for task in visible_tasks:
            _render_task_card(task)
    else:
        st.info("No tasks match your current filters.")


# -------------------- Footer --------------------

st.markdown(
    '<div class="footer">LifeAdmin AI · Personal administration, made simpler.</div>',
    unsafe_allow_html=True,
)
