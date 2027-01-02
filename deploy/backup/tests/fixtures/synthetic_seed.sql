-- Synthetic rows only. No real person, email, or health or journal text.
insert into users (id, email, full_name, password_hash, status, created_at)
select gen_random_uuid(), 'user' || g || '@example.test', 'Synthetic User ' || g, '$argon2id$synthetic',
       case when g <= 3 then 'active' else 'inactive' end, now()
from generate_series(1, 5) as g;

insert into sessions (id, token_hash, user_id, created_at, last_activity_at)
select gen_random_uuid(), encode(sha256(convert_to(u.id::text, 'UTF8')), 'hex'), u.id, now(), now()
from users u where u.status = 'active';

insert into push_subscriptions (id, user_id, endpoint, p256dh, auth, created_at, last_seen_at)
select gen_random_uuid(), u.id, 'https://push.example.test/' || u.id::text, 'synthetic-p256dh', 'synthetic-auth', now(), now()
from users u where u.status = 'active';

insert into notification_outbox (id, event_type, recipient_user_id, dedup_key, payload, status, attempts, next_attempt_at, created_at)
select gen_random_uuid(), 'synthetic_test', u.id, 'synthetic:' || u.id::text, '{}'::jsonb,
       case when row_number() over () = 1 then 'queued' else 'accepted' end, 0, now(), now()
from users u where u.status = 'active';
