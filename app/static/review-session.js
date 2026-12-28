(() => {
    const main = document.querySelector('main');
    const form = main.querySelector('form');
    const status = document.getElementById('review-status');
    let stopped = false, deadline, generation = 0, timer;
    function closeReview() {
        stopped = true;
        clearTimeout(timer);
        main.replaceChildren();
        status.hidden = false;
        status.textContent = 'Review closed. Return the screen to the examiner. Check custody history before retrying.';
    }
    async function check() {
        if (stopped || document.hidden) return;
        const current = ++generation;
        const start = performance.now();
        const body = new URLSearchParams();
        for (const key of ['csrf', 'review_digest']) body.set(key, form.elements[key].value);
        try {
            const response = await fetch('/custody/review-status', {
                method:'POST', body, redirect:'error', cache:'no-store',
                signal: AbortSignal.timeout(6000)
            });
            if (!response.ok) throw new Error();
            const {remaining_ms: ms} = await response.json();
            if (stopped || current !== generation || document.hidden) return;
            if (!Number.isInteger(ms) || ms <= 0) return closeReview();
            deadline = start + ms;
            const left = deadline - performance.now();
            if (left <= 0) return closeReview();
            status.hidden = true;
            main.hidden = false;
            clearTimeout(timer);
            timer = setTimeout(closeReview, left);
        } catch {
            if (current === generation) closeReview();
        }
    }
    form.addEventListener('submit', event => {
        if (stopped || main.hidden || !deadline || performance.now() >= deadline) {
            event.preventDefault();
            closeReview();
        }
    });
    document.addEventListener('visibilitychange', () => {
        if (stopped) return;
        generation++;
        main.hidden = true;
        status.hidden = false;
        if (!document.hidden) check();
    });
    window.addEventListener('pagehide', closeReview);
    setInterval(check, 15000);
    check();
})();
