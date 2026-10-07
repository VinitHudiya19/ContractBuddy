document.addEventListener('DOMContentLoaded', () => {
    const loginTab = document.getElementById('login-tab');
    const registerTab = document.getElementById('register-tab');
    const loginForm = document.getElementById('login-form');
    const registerForm = document.getElementById('register-form');
    const errorAlert = document.getElementById('error-alert');
    const errorMessage = document.getElementById('error-message');
    const successAlert = document.getElementById('success-alert');

    function showError(msg) {
        errorMessage.textContent = msg;
        errorAlert.classList.remove('hidden');
        successAlert.classList.add('hidden');
    }

    function showSuccess() {
        successAlert.classList.remove('hidden');
        errorAlert.classList.add('hidden');
    }

    function clearAlerts() {
        errorAlert.classList.add('hidden');
        successAlert.classList.add('hidden');
    }

    loginTab.addEventListener('click', () => {
        clearAlerts();
        loginTab.classList.add('active');
        registerTab.classList.remove('active');
        loginForm.classList.remove('hidden');
        registerForm.classList.add('hidden');
    });

    registerTab.addEventListener('click', () => {
        clearAlerts();
        registerTab.classList.add('active');
        loginTab.classList.remove('active');
        registerForm.classList.remove('hidden');
        loginForm.classList.add('hidden');
    });

    loginForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        clearAlerts();
        const email = document.getElementById('login-email').value.trim();
        const password = document.getElementById('login-password').value;
        const submitBtn = document.getElementById('btn-login-submit');

        if (!email || !password) {
            showError('Please fill in all fields.');
            return;
        }

        try {
            submitBtn.disabled = true;
            submitBtn.querySelector('span').textContent = 'Signing in...';
            await api.login(email, password);
            window.location.href = 'app.html';
        } catch (err) {
            showError(err.message || 'Invalid email or password.');
        } finally {
            submitBtn.disabled = false;
            submitBtn.querySelector('span').textContent = 'Sign In';
        }
    });

    registerForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        clearAlerts();

        const name = document.getElementById('reg-name').value.trim();
        const email = document.getElementById('reg-email').value.trim();
        const password = document.getElementById('reg-password').value;
        const submitBtn = document.getElementById('btn-register-submit');

        if (!name || !email || !password) {
            showError('Please fill in all fields.');
            return;
        }

        if (password.length < 8) {
            showError('Password must be at least 8 characters long.');
            return;
        }

        try {
            submitBtn.disabled = true;
            submitBtn.querySelector('span').textContent = 'Creating account...';
            await api.register(email, password, name);
            showSuccess();

            setTimeout(() => {
                loginTab.click();
                document.getElementById('login-email').value = email;
                document.getElementById('login-password').focus();
            }, 1500);
        } catch (err) {
            showError(err.message || 'Email might already be taken.');
        } finally {
            submitBtn.disabled = false;
            submitBtn.querySelector('span').textContent = 'Create Account';
        }
    });
});
