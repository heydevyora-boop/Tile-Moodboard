/* The sidebar and sign-in shared by Floor Plan 3D and AI Control. */
(function () {
  'use strict';

  const NAV_ITEMS = [
    { id: 'moodboard', label: 'Mood Board', href: 'mood-board.html' },
    { id: 'generations', label: 'Recent Generations', href: 'recent-generations.html' },
    { id: 'projects', label: 'Projects', href: 'projects.html' },
    { id: 'catalog', label: 'Catalog', href: 'catalog.html' },
    { id: 'library', label: 'De’vyora Library', href: 'devyora-library.html' },
    { id: 'samples', label: 'Sample Placement', href: 'sample-placement.html' },
    { id: 'floorplans', label: 'Floor Plan 3D', href: 'floor-plans.html' },
    { id: 'aicontrol', label: 'AI Control', href: 'ai-admin.html', owner: true },
    { id: 'clients', label: 'Client Wishlists', href: 'client-wishlists.html', owner: true },
  ];

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

  async function boot(active) {
    const user = await CasaApi.requireAuth();
    const admin = ['OWNER', 'ADMIN'].includes(String(user.role || '').toUpperCase());
    document.getElementById('profileInitials').textContent = CasaApi.initials(user.name);
    document.getElementById('profileName').textContent = user.name || user.email;
    document.getElementById('profileRole').textContent = (user.role || '').toUpperCase();
    const nav = document.getElementById('navItems');
    NAV_ITEMS.filter((item) => !item.owner || admin).forEach((item) => {
      const button = document.createElement('button');
      button.className = 'nav-item' + (item.id === active ? ' active' : '');
      button.innerHTML = '<span class="lbl">' + item.label + '</span>';
      button.addEventListener('click', () => { location.href = item.href; });
      nav.appendChild(button);
    });
    document.getElementById('logoutBtn').addEventListener('click', async () => {
      await CasaApi.auth.logout();
      location.href = 'login.html';
    });
    return { user, admin };
  }

  window.Studio = { boot, esc };
})();
