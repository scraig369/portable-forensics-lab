(() => {
    const cv = document.querySelector('input[name="cv"]');
    const alert = document.getElementById('cv-error');
    cv.addEventListener('change', () => {
        const file = cv.files[0];
        let error = '';
        if (file && !/\.pdf$/i.test(file.name)) {
            error = 'Select a PDF. In Word, choose File → Save As → PDF.';
        } else if (file && file.size > 10485760) {
            error = 'The PDF exceeds 10 MiB. Select a smaller PDF.';
        }
        cv.setCustomValidity(error);
        alert.hidden = !error;
        alert.textContent = error;
    });
})();
