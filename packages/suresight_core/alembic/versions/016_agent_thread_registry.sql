DO $$
BEGIN
    IF EXISTS (
        SELECT langgraph_thread_id
        FROM app.pending_confirmations
        WHERE langgraph_thread_id IS NOT NULL
        GROUP BY langgraph_thread_id
        HAVING COUNT(DISTINCT home_id) > 1
            OR COUNT(DISTINCT actor_member_id) > 1
    ) THEN
        RAISE EXCEPTION
            'Cannot register LangGraph threads: a thread ID is already associated with multiple homes or members';
    END IF;
END;
$$;

CREATE TABLE app.agent_threads (
    thread_id TEXT PRIMARY KEY CHECK (length(thread_id) BETWEEN 1 AND 254),
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL,
    CHECK (last_seen_at >= created_at)
);

CREATE INDEX idx_agent_threads_home_member
    ON app.agent_threads (home_id, member_id, last_seen_at DESC);

INSERT INTO app.agent_threads (thread_id, home_id, member_id, created_at, last_seen_at)
SELECT langgraph_thread_id, home_id, actor_member_id, MIN(created_at), MAX(updated_at)
FROM app.pending_confirmations
WHERE langgraph_thread_id IS NOT NULL
GROUP BY langgraph_thread_id, home_id, actor_member_id;
