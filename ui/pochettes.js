/* 🎨 Pochettes des morceaux arrivés : liste des albums du dossier d'arrivée, contrôle (comparaison avec Deezer), choix et remplacement.
   Chargé par index.html après son script (utilise $, esc, api, post, vign, etiquette, MouConfirm). Rien n'est modifié avant « Mettre cette pochette ». */
(function () {
  'use strict';
  var LISTE = [], CHARGE = false, A = null, CHOIX = null, TS = Date.now(), timerMsg = null, timerCtl = null;
  var norm = function (s) { return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase(); };
  var STATUT = {
    douteuse: '<i class="p-douteuse">⚠️ douteuse</i>', absente: '<i class="p-douteuse">⚠️ sans pochette</i>',
    ok: '<i class="p-ok">✔ comme Deezer</i>', inconnue: '<i>❔ Deezer ne la connaît pas</i>', a_controler: '<i>à contrôler</i>'
  };

  function pnote(t, k) { $('pochMsg').innerHTML = t ? '<div class="note ' + (k || '') + '">' + esc(t) + '</div>' : ''; }
  function fnote(t, k) {
    var m = $('pochNote'); m.textContent = t; m.className = 'fi-msg ' + (k || ''); m.hidden = !t;
    clearTimeout(timerMsg); if (t) timerMsg = setTimeout(function () { m.hidden = true; }, k === 'err' ? 12000 : 6000);
  }
  function urlActuelle(id) { return '/api/pochettes/' + id + '/actuelle?t=' + TS; }

  // ------------------------------------------------------------------ la liste
  function carte(a) {
    var img = '<img loading="lazy" alt="" src="' + urlActuelle(a.id) + '" onerror="this.outerHTML=\'<div class=&quot;bib-sans&quot;>pas de pochette</div>\'">';
    return '<button type="button" class="bib-carte" data-id="' + a.id + '">' + img + '<b>' + esc(a.album) + '</b><span class="muted" style="font-size:.78rem">' + esc(a.artiste) +
      '</span><span class="bib-pills">' + (STATUT[a.statut] || '') + (a.choisie ? '<i class="p-ok">🎨 choisie</i>' : '') + '</span></button>';
  }
  function dessinerListe() {
    var q = norm($('pochQ').value), seul = $('pochDouteuses').checked;
    var l = LISTE.filter(function (a) {
      return (!q || norm(a.artiste + ' ' + a.album).indexOf(q) >= 0) && (!seul || a.statut === 'douteuse' || a.statut === 'absente');
    });
    $('pochListe').innerHTML = l.length ? l.map(carte).join('') : '<p class="muted">' + (LISTE.length ? 'Aucun album ne correspond.' : 'Aucun album dans ce dossier pour l’instant.') + '</p>';
    var dout = LISTE.filter(function (a) { return a.statut === 'douteuse' || a.statut === 'absente'; }).length;
    var nonv = LISTE.filter(function (a) { return a.statut === 'a_controler'; }).length;
    $('pochCompte').textContent = LISTE.length ? (l.length + ' album' + (l.length > 1 ? 's' : '') + (l.length !== LISTE.length ? ' sur ' + LISTE.length : '') +
      ' · ' + dout + ' douteuse' + (dout > 1 ? 's' : '') + (nonv ? ' · ' + nonv + ' pas encore contrôlé' + (nonv > 1 ? 's' : '') : '')) : '';
  }
  function suivreControle(c) {
    clearTimeout(timerCtl);
    $('pochControler').disabled = !!c.en_cours;
    if (c.en_cours) {
      pnote('Contrôle en cours : ' + c.fait + ' / ' + c.total + ' albums (' + c.douteuses + ' douteuse' + (c.douteuses > 1 ? 's' : '') + ' pour l’instant)…');
      timerCtl = setTimeout(charger, 3000);
    } else if (c.erreur) pnote('Contrôle interrompu : ' + c.erreur, 'err');
    else if (c.fin && c.total) pnote('Contrôle terminé : ' + c.total + ' album' + (c.total > 1 ? 's' : '') + ' regardé' + (c.total > 1 ? 's' : '') + ', ' + c.douteuses + ' douteuse' + (c.douteuses > 1 ? 's' : '') + '.', c.douteuses ? 'warn' : '');
  }
  async function charger() {
    var d = await api('/api/pochettes');
    if (d.error) return pnote(d.error, 'err');
    $('pochRacine').textContent = d.racine;
    if (!d.existe) { LISTE = []; dessinerListe(); return pnote('Le dossier ' + d.racine + ' est introuvable (le partage est-il monté ?).', 'err'); }
    LISTE = d.albums || []; CHARGE = true;
    if (!d.controle.en_cours) pnote('');
    dessinerListe(); suivreControle(d.controle);
  }
  async function controler() {
    var tout = await MouConfirm('Contrôler les pochettes ?\n« Les nouveaux » : seulement les albums jamais contrôlés ou dont la pochette a changé.\n« Tout » : tous les albums de nouveau.', {ok: 'Les nouveaux', annuler: 'Tout'});
    var d = await post('/api/pochettes/controler', {tout: !tout});
    if (d.error) return pnote(d.error, 'err');
    suivreControle(d.controle);
  }

  // ------------------------------------------------------------------ la fiche d'un album
  function dessinerFiche() {
    var a = A, h = '<div class="bib-haut"><h2>' + esc(a.album) + '</h2><div class="muted">' + esc(a.artiste) + ' · ' + a.morceaux.length + ' morceau' + (a.morceaux.length > 1 ? 'x' : '') + '</div>';
    h += '<div class="bib-pills" style="margin-top:6px">' + (STATUT[a.statut] || '') + '</div></div><div class="fi-corps">';
    h += '<section class="fi"><h3>🖼️ Pochette actuelle</h3><div class="bande">' +
      (a.a_pochette ? vign('carre actuelle fixe', urlActuelle(a.id), '<span class="actu">✔ Actuelle</span>', false, 'data-fixe="1"') : '<div class="muted" style="padding:10px">Pas de pochette.</div>') + '</div></section>';
    h += '<section class="fi"><h3>✨ Propositions</h3><div class="aide">Touche celle qui te plaît, puis « Mettre cette pochette » en bas.</div><div class="bande">';
    (a.candidats || []).forEach(function (c) {
      h += vign('carre', c.apercu || c.url, etiquette(c.source), CHOIX === c.url, 'data-url="' + esc(c.url) + '"');
    });
    if (!(a.candidats || []).length) h += '<div class="muted" style="padding:10px">Aucune pochette trouvée : ajoute la tienne ci-dessous.</div>';
    h += '</div><div class="ajout-img"><button type="button" class="btn small ghost" data-poch-fichier>📁 Ajouter un fichier</button><button type="button" class="btn small ghost" data-poch-lien>🔗 Ajouter une adresse</button>' +
      '<button type="button" class="btn small ghost" data-poch-chercher>🔄 Chercher de nouveau</button></div></section>';
    h += '<section class="fi"><h3>🎵 Morceaux</h3><ul class="poch-morceaux">' + a.morceaux.map(function (m) { return '<li>' + esc(m) + '</li>'; }).join('') + '</ul></section></div>';
    $('pochCorps').innerHTML = h;
    $('pochAppliquer').disabled = !CHOIX;
    $('pochResume').textContent = CHOIX ? 'Pochette choisie : touche « Mettre cette pochette ».' : 'Choisis une proposition.';
  }
  function redessiner() { var y = $('poch').scrollTop; dessinerFiche(); $('poch').scrollTop = y; }
  async function ouvrir(id, actualiser) {
    pnote('Recherche des pochettes (quelques secondes la première fois)…');
    var d = await api('/api/pochettes/' + id + (actualiser ? '?actualiser=1' : ''));
    if (d.error) return pnote(d.error, 'err');
    pnote(''); A = d; CHOIX = null;
    dessinerFiche(); $('poch').classList.add('ouvert'); $('poch').scrollTop = 0; document.body.style.overflow = 'hidden';
  }
  function fermer() { $('poch').classList.remove('ouvert'); document.body.style.overflow = ''; A = null; CHOIX = null; if (CHARGE) charger(); }
  async function envoyer(fichier, lien) {
    fnote('Envoi de l’image…', '');
    var fd = new FormData(); if (fichier) fd.append('fichier', fichier); if (lien) fd.append('lien', lien);
    var r, d;
    try { r = await fetch('/api/pochettes/' + A.id + '/image', {method: 'POST', body: fd}); d = await r.json(); }
    catch (x) { d = {error: 'Envoi impossible' + (r ? ' (code ' + r.status + ')' : '') + '.'}; }
    if ((r && !r.ok) || d.error) return fnote(d.error || 'Ajout impossible.', 'err');
    A = d; CHOIX = (d.candidats.filter(function (c) { return c.source === 'toi'; })[0] || {}).url || null;
    redessiner(); fnote('Image ajoutée et choisie (étiquette « toi »). Touche « Mettre cette pochette » pour la poser.', '');
  }
  async function appliquer() {
    if (!CHOIX || !A) return;
    var ok = await MouConfirm('Remplacer la pochette de « ' + A.album + ' » ?\nElle sera posée dans cover.jpg et dans ' + A.morceaux.length + ' morceau' + (A.morceaux.length > 1 ? 'x' : '') + ' (le son n’est pas touché). L’ancienne est sauvegardée.', {ok: 'Remplacer', annuler: 'Annuler'});
    if (!ok) return;
    $('pochAppliquer').disabled = true; fnote('Pose de la pochette…', '');
    var d = await post('/api/pochettes/' + A.id + '/appliquer', {url: CHOIX});
    if (d.error) { $('pochAppliquer').disabled = false; return fnote(d.error, 'err'); }
    TS = Date.now();
    var txt = 'Pochette posée' + (d.faits.length ? ' (cover.jpg + ' + d.faits.length + ' morceau' + (d.faits.length > 1 ? 'x' : '') + ')' : ' (cover.jpg)') + '.';
    if (d.erreurs && d.erreurs.length) txt += ' Problèmes : ' + d.erreurs.join(' ; ');
    var f = await api('/api/pochettes/' + A.id);
    if (!f.error) { A = f; CHOIX = null; redessiner(); }
    fnote(txt, d.erreurs && d.erreurs.length ? 'warn' : '');
  }

  // ------------------------------------------------------------------ branchements
  $('pochPanel').addEventListener('toggle', function () { if ($('pochPanel').open && !CHARGE) charger(); });
  $('pochQ').addEventListener('input', dessinerListe);
  $('pochDouteuses').addEventListener('change', dessinerListe);
  $('pochActualiser').addEventListener('click', function () { TS = Date.now(); charger(); });
  $('pochControler').addEventListener('click', controler);
  $('pochListe').addEventListener('click', function (e) { var c = e.target.closest('.bib-carte'); if (c) ouvrir(c.dataset.id); });
  $('pochFermer').addEventListener('click', fermer);
  $('pochAppliquer').addEventListener('click', appliquer);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && $('poch').classList.contains('ouvert')) fermer(); });
  $('pochFichier').addEventListener('change', function () { var f = $('pochFichier').files[0]; $('pochFichier').value = ''; if (f && A) envoyer(f, null); });
  $('pochCorps').addEventListener('click', async function (e) {
    var v = e.target.closest('button.vign');
    if (v && v.dataset.url && !v.dataset.fixe) { CHOIX = CHOIX === v.dataset.url ? null : v.dataset.url; return redessiner(); }
    if (e.target.closest('[data-poch-fichier]')) return $('pochFichier').click();
    if (e.target.closest('[data-poch-chercher]')) return ouvrir(A.id, true);
    if (e.target.closest('[data-poch-lien]')) {
      var lien = await (window.MouPrompt ? MouPrompt('Adresse de l’image (https://…)', '', {}) : Promise.resolve(window.prompt('Adresse de l’image (https://…)')));
      if (lien && lien.trim()) envoyer(null, lien.trim());
    }
  });
})();
