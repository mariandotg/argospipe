UPDATE jobs SET status = 'closed'
WHERE status = 'open'
    AND NOT EXISTS (SELECT 1 FROM job_sources WHERE job_sources.fingerprint = jobs.fingerprint);
