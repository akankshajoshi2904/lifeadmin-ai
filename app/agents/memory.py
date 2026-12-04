from app.task_manager import get_tasks


def get_memory(session_id):
    """Retrieve only tasks belonging to the current session."""
    tasks = get_tasks(session_id=session_id)
    memory = []

    for task in tasks:
        memory.append({
            "id": task[0],
            "title": task[1],
            "due_date": task[2],
            "priority": task[3] or "Medium",
            "status": task[4] or "Pending",
            "due_time": task[5] if len(task) > 5 else None,
            "category": task[6] if len(task) > 6 else None,
            "notes": task[7] if len(task) > 7 else None,
            "priority_source": task[8] if len(task) > 8 else "user",
        })

    return memory
