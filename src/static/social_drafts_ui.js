// Local ONE OS drafts only. No platform client, credentials or background posts.
// Mount on an attached element; dispose on project/view/session changes:
// const close = OneSocialDrafts.mount(host, {projectId, api, isCurrent: id => ...});
(function (root) {
  'use strict';
  const mounts = new WeakMap();
  const platforms = new Map([
    ['tiktok', 'TikTok'], ['facebook', 'Facebook'],
    ['instagram', 'Instagram'], ['youtube', 'YouTube'],
  ]);
  const validId = id => Number.isSafeInteger(id) && id > 0;
  const validAlias = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(value);
  const validMediaVersion = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  const validPostTime = value => {
    if (typeof value !== 'string' || !/^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$/.test(value)) return false;
    const iso = value.replace(' ', 'T') + '.000Z';
    const parsed = new Date(iso);
    return Number.isFinite(parsed.getTime()) && parsed.toISOString() === iso;
  };
  const validOptionalPostTime = row => !Object.hasOwn(row, 'manual_posted_at') || validPostTime(row.manual_posted_at);
  const recordedLabel = time => '你已登记手动发布 · 平台未核验（' + time + ' UTC）';
  const el = (tag, text = '', cls = '') => {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = cls;
    return node;
  };
  function field(title, control) {
    const label = el('label');
    label.append(el('span', title), control);
    return label;
  }
  function option(value, text) {
    const node = el('option', text);
    node.value = String(value);
    return node;
  }
  function requestKey() {
    const bytes = root.crypto.getRandomValues(new Uint8Array(16));
    return 'draft-' + Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
  }

  async function requestWithDeadline(api, url, body, active) {
    const timeout = setTimeout(() => active.abort(), 30000);
    try {
      // Unlock even if a custom adapter ignores abort while reading the response.
      const aborted = new Promise((_, reject) => {
        active.signal.addEventListener('abort', () => reject(Error('aborted')), {once: true});
      });
      const result = await Promise.race([aborted, api(url, body, body ? 'POST' : 'GET', active.signal)]);
      if (active.signal.aborted) throw Error('aborted');
      return result;
    } finally {
      clearTimeout(timeout);
    }
  }

  function recentDrafts(pid, path, api, live, readDraftMedia) {
    const box = el('details'), refresh = el('button', '读取最近草稿');
    const status = el('p', '', 'muted'), list = el('div'), preview = el('div');
    let active = null;
    const items = new Set();
    const open = () => box.open && live();
    refresh.type = 'button';
    status.setAttribute('role', 'status');
    box.append(el('summary', '最近保存的草稿'),
      el('p', '最多 20 条，仅查看本项目已保存的草稿。不填入当前文案，不提交平台。', 'muted'), refresh, status, list);

    function controls() {
      refresh.disabled = !!active;
      for (const button of items) button.disabled = !!active;
    }
    function clear() {
      preview.replaceChildren();
      preview.remove();
      items.clear();
      list.replaceChildren();
    }
    function reset() {
      const abandoned = active;
      active = null;
      abandoned?.abort();
      clear();
      status.textContent = '';
      refresh.textContent = '读取最近草稿';
      controls();
    }
    box.ontoggle = () => { if (!open()) reset(); };

    async function read(url, show, failed, adapter = api, body) {
      const request = active = new root.AbortController();
      controls();
      const current = () => active === request && open();
      try {
        const result = await requestWithDeadline(adapter, url, body, request);
        if (current()) show(result);
      } catch (error) {
        if (current()) failed(error);
      } finally {
        if (active === request) {
          active = null;
          if (open()) controls(); else reset();
        }
      }
    }
    refresh.onclick = () => {
      if (!open() || active) return;
      clear();
      status.textContent = '正在读取最近草稿…';
      return read(path, result => {
        const rows = result?.drafts;
        if (result?.project_id !== pid || !Array.isArray(rows) || rows.length > 20 ||
            new Set(rows.map(row => row?.id)).size !== rows.length || rows.some(row =>
              !validId(row?.id) || row.project_id !== pid || !platforms.has(row.platform) ||
              !validAlias(row.account_ref) || !validOptionalPostTime(row) || typeof row.created !== 'string' ||
              !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(row.created))) throw Error('invalid');
        refresh.textContent = '刷新最近草稿';
        status.textContent = rows.length ? '已读取 ' + rows.length + ' 份本地草稿。' : '本项目还没有已保存的草稿。';
        for (const summary of rows) {
          const row = el('div', '', 'task'), view = el('button', '查看草稿');
          view.type = 'button';
          view.setAttribute('aria-label', '查看草稿 #' + summary.id);
          const ledger = el('p', summary.manual_posted_at ? recordedLabel(summary.manual_posted_at) : '', 'muted');
          view.onclick = () => showDraft(summary, row, view, ledger);
          items.add(view);
          row.append(el('p', '#' + summary.id + ' · ' + platforms.get(summary.platform) + ' · ' + summary.account_ref),
            el('p', summary.created + ' UTC', 'muted'), ledger, view);
          list.append(row);
        }
      }, () => { status.textContent = '未能读取本项目的草稿，请重试。'; });
    };
    function showDraft(summary, row, view, ledger) {
      if (!open() || active || !items.has(view) || !row.isConnected) return;
      const message = el('p', '正在核对草稿…', 'muted');
      message.setAttribute('role', 'status');
      preview.replaceChildren(message);
      preview.remove();
      row.append(preview);
      return read(path + '/' + summary.id, saved => {
        const text = saved?.caption;
        if (saved?.id !== summary.id || saved?.project_id !== pid ||
            saved.status !== 'local_draft' || saved.submitted !== false || saved.published !== false ||
            saved.account_ref !== summary.account_ref || saved.platform !== summary.platform ||
            saved.created !== summary.created || !validOptionalPostTime(saved) ||
            (summary.manual_posted_at && saved.manual_posted_at !== summary.manual_posted_at) ||
            !validId(saved.asset_id) ||
            typeof text !== 'string' || !text.trim() || text.length > 4400 || [...text].length > 2200 ||
            /[\x00-\x08\x0b-\x1f]/.test(text)) throw Error('invalid');
        const copy = el('button', '复制草稿文案');
        copy.type = 'button';
        copy.onclick = async () => {
          const readable = () => open() && copy.isConnected;
          if (!readable()) return;
          try {
            await root.navigator.clipboard.writeText(text);
            if (readable()) message.textContent = '已复制草稿文案。';
          } catch {
            if (readable()) message.textContent = '无法自动复制，请长按或选中草稿文案复制。';
          }
        };
        message.textContent = '本地草稿 · ONE OS 未提交、未发布；不代表平台上的实际状态。';
        preview.append(el('p', text, 'pre'), copy);
        if (typeof readDraftMedia === 'function' && validMediaVersion(saved.media_version)) {
          const download = el('button', '下载这份草稿的素材');
          download.type = 'button';
          download.onclick = async () => {
            if (!open() || active || !download.isConnected) return;
            download.disabled = true;
            message.textContent = '正在核对并下载原素材…';
            try {
              await read(path + '/' + summary.id + '/media', ({name, blob}) => {
                if (!download.isConnected) return;
                const url = root.URL.createObjectURL(blob);
                const link = el('a');
                link.href = url;
                link.download = name;
                document.body.append(link);
                try { link.click(); } finally {
                  link.remove();
                  setTimeout(() => root.URL.revokeObjectURL(url), 1000);
                }
                message.textContent = '已交给浏览器下载，未提交平台。';
              }, error => {
                const reason = error?.message;
                message.textContent = reason === '草稿素材已变化，不能按原稿重放' || reason === '草稿不存在或不可访问' ?
                  reason : '未能下载这份草稿的素材，请重试。';
              }, (url, _body, _method, signal) => readDraftMedia(url, saved.media_version, signal));
            } finally {
              if (open() && download.isConnected) download.disabled = false;
            }
          };
          preview.append(download);
        }
        const markArea = el('div');
        markArea.setAttribute('role', 'group');
        markArea.setAttribute('aria-label', '手动发布登记');
        preview.append(markArea);
        function fresh() { return open() && !active && markArea.isConnected; }
        function recorded(time) {
          summary.manual_posted_at = time;
          ledger.textContent = recordedLabel(time);
          markArea.replaceChildren(el('p', recordedLabel(time), 'muted'),
            el('p', '再次发布前，请到平台核对，避免重复发布。', 'muted'));
          message.textContent = '本地草稿 · ONE OS 未提交平台。';
        }
        if (saved.manual_posted_at) {
          recorded(saved.manual_posted_at);
        } else {
          ledger.textContent = '';
          if (validMediaVersion(saved.media_version)) showMark();
        }
        function showMark() {
          const mark = el('button', '登记手动发布');
          mark.type = 'button';
          mark.onclick = () => {
            if (!fresh() || !mark.isConnected) return;
            const confirm = el('button', '确认：我已在平台手动发布', 'primary');
            const cancel = el('button', '取消登记');
            confirm.type = cancel.type = 'button';
            cancel.onclick = () => { if (fresh() && cancel.isConnected) showMark(); };
            confirm.onclick = () => {
              if (!fresh() || !confirm.isConnected) return;
              const progress = el('p', '正在写入本地登记…', 'muted');
              progress.setAttribute('role', 'status');
              markArea.replaceChildren(progress);
              return read(path + '/' + summary.id + '/manual-post', result => {
                if (result?.id !== summary.id || result?.project_id !== pid ||
                    result.status !== 'user_reported' || result.platform_verified !== false ||
                    !validPostTime(result.manual_posted_at)) throw Error('invalid');
                recorded(result.manual_posted_at);
              }, () => {
                ledger.textContent = '手动发布登记结果待核对';
                progress.textContent = '登记结果未确认。请重新查看草稿核对本地记录；再次发布前，请先到平台核对。';
              }, api, {media_version: saved.media_version});
            };
            markArea.replaceChildren(el('p', '只在你已用此草稿在 ' + platforms.get(saved.platform) +
              ' 的目标账号手动发布后确认。账号别名：' + saved.account_ref +
              '。这一步只写入本地记录，不会发送到平台。', 'muted'), confirm, cancel);
            confirm.focus();
          };
          markArea.replaceChildren(mark);
        }
      }, error => {
        const reason = error?.message;
        message.textContent = reason === '草稿素材已变化，不能按原稿重放' || reason === '草稿不存在或不可访问' ?
          reason : '未能核实这份本地草稿，请刷新列表后重试。';
      });
    }
    return {box, reset};
  }

  // Only the user's selections may supply product attributes. No free-form
  // text, filenames, project names or media are inputs to these templates.
  const styles = new Map([
    ['', '不指定'], ['sneakers', '运动鞋'], ['low-top sneakers', '低帮运动鞋'],
    ['high-top sneakers', '高帮运动鞋'], ['loafers', '乐福鞋'], ['flats', '平底鞋'],
    ['heels', '高跟鞋'], ['boots', '靴子'], ['ankle boots', '短靴'], ['sandals', '凉鞋'],
  ]);
  const colors = new Map([
    ['', '不指定'], ['black', '黑色'], ['white', '白色'], ['gray', '灰色'],
    ['black-and-white', '黑白双色'], ['cream', '米白色'], ['brown', '棕色'],
    ['blue', '蓝色'], ['green', '绿色'], ['red', '红色'], ['pink', '粉色'],
  ]);
  function shoeHooks(platform, style, color) {
    if (!styles.has(style) || !colors.has(color)) return [];
    const pair = (color ? color + ' ' : '') + (style || 'shoes');
    switch (platform) {
      case 'tiktok': return [
        `Quick vote: Would you wear these ${pair}?`,
        `Jeans or cargos with these ${pair}?`,
        `What's the first detail you noticed on these ${pair}?`,
      ];
      case 'facebook': return [
        `Where would you wear these ${pair} this weekend?`,
        `Who comes to mind when you see these ${pair}?`,
        `What's already in your closet that would go with these ${pair}?`,
      ];
      case 'instagram': return [
        `Describe these ${pair} in three words.`,
        `These ${pair} with a monochrome look or a pop of color?`,
        `Build a look around these ${pair}. What goes on top?`,
      ];
      case 'youtube': return [
        `${pair[0].toUpperCase() + pair.slice(1)}: What stands out at first glance?`,
        `Could these ${pair} work for both day and night?`,
        `One pair for a weekend trip: Would you pack these ${pair}?`,
      ];
      default: return [];
    }
  }

  function hookPicker(asset, platform, caption, ready, changed) {
    const box = el('details'), style = el('select'), color = el('select');
    const generate = el('button'), list = el('div'), message = el('p', '', 'muted');
    const picks = [];
    let previousAsset = asset.value, previousPlatform = platform.value;
    for (const [value, label] of styles) style.append(option(value, label));
    for (const [value, label] of colors) color.append(option(value, label));
    style.autocomplete = color.autocomplete = 'off';
    generate.type = 'button';
    message.setAttribute('aria-live', 'polite');
    box.append(el('summary', '鞋类英文钩子标题（可选）'),
      el('p', '只用你手动确认的选项，不识别图片。留空可生成通用标题。', 'muted'),
      field('鞋型', style), field('颜色', color), generate, message, list);

    function clear() {
      picks.length = 0;
      list.replaceChildren();
      message.textContent = '';
    }
    function sync() {
      if (asset.value !== previousAsset) {
        previousAsset = asset.value;
        style.value = color.value = '';
        clear();
      }
      if (platform.value !== previousPlatform) {
        previousPlatform = platform.value;
        clear();
      }
      const target = platforms.get(platform.value);
      generate.textContent = target ? '生成 ' + target + ' 英文标题' : '请先选择目标平台';
      const locked = !ready();
      style.disabled = color.disabled = locked;
      generate.disabled = locked || !target;
      for (const {use, copy} of picks) {
        use.disabled = locked || !!caption.value;
        copy.disabled = locked;
      }
      if (picks.length) {
        const hint = caption.value ? '已有文案，不会覆盖。可复制标题，或清空文案后采用。' :
          '点「采用」填入文案，不会自动保存或发布。';
        if (message.textContent !== hint) message.textContent = hint;
      }
    }
    style.oninput = style.onchange = color.oninput = color.onchange = clear;
    generate.onclick = () => {
      if (!ready()) return;
      sync();
      clear();
      for (const text of shoeHooks(platform.value, style.value, color.value)) {
        const row = el('div', '', 'row task'), title = el('p', text);
        const use = el('button', '采用'), copy = el('button', '复制');
        row.setAttribute('role', 'group');
        row.setAttribute('aria-label', '英文标题 ' + (picks.length + 1));
        title.lang = 'en';
        use.type = copy.type = 'button';
        use.onclick = () => {
          if (!ready() || !row.isConnected || caption.value) return;
          caption.value = text;
          changed();
          caption.focus();
        };
        copy.onclick = async () => {
          if (!ready() || !row.isConnected) return;
          try {
            await root.navigator.clipboard.writeText(text);
            if (ready() && row.isConnected) message.textContent = '已复制英文标题。';
          } catch {
            if (ready() && row.isConnected) message.textContent = '无法自动复制，请长按或选中英文标题复制。';
          }
        };
        const buttons = el('div', '', 'row');
        buttons.append(use, copy);
        row.append(title, buttons);
        list.append(row);
        picks.push({use, copy});
      }
      sync();
    };
    return {box, sync};
  }

  function mount(container, {projectId: pid, api, isCurrent, readDraftMedia}) {
    mounts.get(container)?.();
    const panel = el('section'), title = el('h3', '社交草稿 · 仅本地');
    const info = el('p', '仅保存在本项目中，不提交平台、不发布。请只使用有权使用的素材。', 'muted');
    const status = el('p'), preview = el('div', '', 'task');
    status.setAttribute('role', 'status');
    panel.append(title, info);
    container.append(panel);

    const asset = el('select'), platform = el('select'), account = el('input'), caption = el('textarea');
    const refresh = el('button', '刷新素材'), save = el('button', '保存本地草稿', 'primary');
    const inputs = [asset, platform, account, caption];
    let disposed = false, busy = false, controller = null, attempt = null, recent = null;
    const assets = new Map();
    function dispose() {
      if (disposed) return;
      disposed = true;
      controller?.abort();
      recent?.reset();
      attempt = null;
      assets.clear();
      account.value = caption.value = '';
      preview.replaceChildren();
      panel.remove();
      mounts.delete(container);
    }
    mounts.set(container, dispose);
    if (!validId(pid)) {
      panel.append(el('p', '请先在项目中心选择项目。'));
      return dispose;
    }
    const live = () => !disposed && panel.isConnected && isCurrent(pid);
    const path = '/projects/' + pid;
    const drafts = path + '/social/drafts';
    refresh.type = save.type = 'button';
    account.placeholder = '例如 shop.us，仅填本地别名，不填密码或密钥';
    account.autocomplete = 'off';
    account.maxLength = 64;
    caption.maxLength = 2200;
    caption.placeholder = '写下这份草稿的文案';
    for (const [key, text] of platforms) platform.append(option(key, text));
    const actions = el('div', '', 'row');
    actions.append(refresh, save);
    const hooks = hookPicker(asset, platform, caption, () => !busy && live(), changed);
    recent = recentDrafts(pid, drafts, api, live, readDraftMedia);
    panel.append(field('项目素材', asset), field('目标平台', platform),
      hooks.box, field('账号别名（区分大小写）', account), field('文案', caption), actions, status, preview, recent.box);

    function values() {
      return {platform: platform.value, account_ref: account.value.trim(),
        asset_id: Number(asset.value), caption: caption.value.trim().replace(/\r\n/g, '\n').normalize('NFC')};
    }
    function controls() {
      const current = values();
      const match = attempt && attempt.signature === JSON.stringify(current);
      for (const input of inputs) input.disabled = busy;
      hooks.sync();
      refresh.disabled = busy;
      save.disabled = busy || !assets.has(current.asset_id);
      save.textContent = !match ? '保存本地草稿' : attempt.receipt ? '重新核对草稿' : '用原请求重试';
    }
    function changed() {
      if (!live()) return dispose();
      preview.replaceChildren();
      if (!busy && assets.size) status.textContent = '';
      controls();
    }
    for (const input of inputs) input.oninput = input.onchange = changed;

    async function request(url, body) {
      if (!live()) throw Error('stale');
      const active = controller = new root.AbortController();
      try {
        const result = await requestWithDeadline(api, url, body, active);
        if (!live()) throw Error('stale');
        return result;
      } finally {
        controller = null;
      }
    }

    async function loadAssets() {
      if (busy || !live()) return;
      busy = true;
      const previous = asset.value;
      preview.replaceChildren();
      assets.clear();
      asset.replaceChildren(option('', '请选择本项目已上传的图片或视频'));
      controls();
      status.textContent = '正在读取项目素材…';
      try {
        const result = await request(path);
        if (!live() || result?.project?.id !== pid || !Array.isArray(result.assets)) throw Error('stale');
        title.textContent = '社交草稿 · ' + (result.project.name || '项目 #' + pid);
        for (const row of result.assets) {
          if (!validId(row?.id) || (row.project_id != null && row.project_id !== pid)) continue;
          if (row.kind !== 'video' && row.kind !== 'image' &&
              !(row.kind === 'file' && /\.(jpe?g|png|webp)$/i.test(row.name))) continue;
          assets.set(row.id, {name: row.name, video: row.kind === 'video', size: row.size});
          asset.append(option(row.id, '#' + row.id + ' · ' + row.name));
        }
        if (assets.has(Number(previous))) asset.value = previous;
        status.textContent = assets.size ? '' : '暂无可用素材。请先上传项目图片或视频，再刷新素材。';
      } catch {
        if (live()) status.textContent = '未能确认项目素材，请刷新素材重试。';
      } finally {
        busy = false;
        if (live()) controls(); else dispose();
      }
    }

    function validReceipt(row, data) {
      const expected = assets.get(data.asset_id), actual = assets.get(row?.asset_id);
      if (!expected || !actual || expected.video !== actual.video || expected.size !== actual.size) return false;
      return validId(row?.id) && row.project_id === pid && row.status === 'local_draft' &&
        row.submitted === false && row.published === false &&
        row.platform === data.platform && row.account_ref === data.account_ref &&
        row.caption === data.caption;
    }
    save.onclick = async () => {
      if (busy) return;
      if (!live()) return dispose();
      const data = values(), signature = JSON.stringify(data);
      preview.replaceChildren();
      if (!assets.has(data.asset_id) || !platforms.has(data.platform)) {
        status.textContent = '请选择本项目素材和目标平台。';
        return;
      }
      if (!validAlias(data.account_ref)) {
        status.textContent = '请填本地别名：以字母或数字开头，可带点、下划线和短横线，最多 64 位。';
        return;
      }
      if (!data.caption || data.caption.length > 2200 || /[\x00-\x08\x0b-\x1f]/.test(data.caption)) {
        status.textContent = '请填写有效文案（最多 2200 字）。';
        return;
      }
      if (attempt?.signature !== signature) {
        try { attempt = {signature, key: requestKey(), receipt: null}; }
        catch { status.textContent = '无法生成安全请求编号，未保存。'; return; }
      }
      busy = true;
      controls();
      try {
        if (!attempt.receipt) {
          status.textContent = '正在保存本地草稿…';
          const row = await request(drafts, {...data, idempotency_key: attempt.key});
          if (!live() || !validReceipt(row, data) || typeof row.duplicate !== 'boolean' ||
              (!row.duplicate && row.asset_id !== data.asset_id)) throw Error('invalid');
          // Re-uploading identical bytes may legitimately reuse an older asset ID.
          attempt.receipt = {id: row.id, asset: row.asset_id, duplicate: row.duplicate};
        }
        const saved = attempt.receipt;
        status.textContent = '正在读回并核对草稿…';
        const row = await request(drafts + '/' + saved.id);
        if (!live() || !validReceipt(row, data) || row.id !== saved.id ||
            row.asset_id !== saved.asset || JSON.stringify(values()) !== signature) throw Error('invalid');
        const media = '#' + row.asset_id + ' · ' + assets.get(row.asset_id).name;
        preview.append(el('strong', platforms.get(row.platform) + ' · ' + row.account_ref),
          el('p', media + (row.asset_id === data.asset_id ? '' : '（已复用旧稿素材，请核对）'), 'muted'),
          el('p', row.caption, 'pre'));
        status.textContent = (saved.duplicate ? '已复用' : '已保存') + '并读回本地草稿 #' +
          row.id + '。未提交平台、未发布。';
      } catch (error) {
        if (!live()) return;
        const message = error?.message;
        if (attempt.receipt) status.textContent = '已收到本地草稿编号，但读回未核实。请重新核对，不会重复保存。';
        else if (message === '紧急停止中，不创建草稿' || message === '素材不存在或不可访问' ||
                 message === '同一请求编号不能用于不同草稿') status.textContent = message;
        else status.textContent = '保存结果未确认。请核对素材和文案，或用原请求重试。';
      } finally {
        busy = false;
        if (live()) controls(); else dispose();
      }
    };
    refresh.onclick = loadAssets;
    loadAssets();
    return dispose;
  }
  root.OneSocialDrafts = Object.freeze({mount});
})(window);
