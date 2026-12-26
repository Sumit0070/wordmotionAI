const $ = (id) => document.getElementById(id);
const promptInput = $('promptInput');
const durationInput = $('durationInput');
const durationUnit = $('durationUnit');
const clipLength = $('clipLength');
const aspectRatio = $('aspectRatio');
let resolution = '1080p';
let activeJob = null;
let pollHandle = null;
let toastHandle = null;

const rate = { '1080p': 0.246, '480p': 0.066 };

function secondsRequested() {
  const value = Number(durationInput.value);
  if (!Number.isFinite(value) || value <= 0) return 0;
  const multiplier = durationUnit.value === 'hours' ? 3600 : durationUnit.value === 'minutes' ? 60 : 1;
  return value * multiplier;
}
function displayTime(seconds) {
  if (seconds >= 3600) return `${(seconds / 3600).toLocaleString(undefined,{maximumFractionDigits:2})} hr`;
  if (seconds >= 60) return `${(seconds / 60).toLocaleString(undefined,{maximumFractionDigits:2})} min`;
  return `${seconds.toLocaleString(undefined,{maximumFractionDigits:1})} sec`;
}
function estimate() {
  const total = secondsRequested();
  const segment = Number(clipLength.value);
  const count = total > 0 ? Math.ceil(total / segment) : 0;
  let providerSeconds = 0;
  for (let i = 0; i < count; i++) {
    providerSeconds += Math.max(3, Math.ceil(Math.min(segment, Math.max(0, total - i * segment))));
  }
  const cost = providerSeconds * rate[resolution];
  $('estimateMeta').textContent = `${count.toLocaleString()} scenes · about ${providerSeconds.toLocaleString()} generated seconds`;
  $('estimateValue').innerHTML = `$${cost.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})} <small>USD</small>`;
  return { total, count, providerSeconds, cost };
}
function showToast(message) {
  const toast = $('toast');
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastHandle);
  toastHandle = setTimeout(() => toast.classList.remove('show'), 3800);
}
function setBusy(busy) {
  $('generateButton').disabled = busy;
  $('generateButton').querySelector('span:nth-child(2)').textContent = busy ? 'Rendering your video…' : 'Generate video';
  $('generateButton').querySelector('.button-sparkle').textContent = busy ? '◌' : '✦';
}
function showPreviewState(title, subtitle) {
  $('previewTitle').textContent = title;
  $('previewSubtitle').textContent = subtitle;
  $('previewTitle').parentElement.hidden = false;
}
function updateSettings() { estimate(); }

promptInput.addEventListener('input', () => {
  $('charCount').textContent = `${promptInput.value.length.toLocaleString()} / 52,000`;
});
[durationInput, durationUnit, clipLength, aspectRatio].forEach(el => el.addEventListener('input', updateSettings));
$('resolutionChoices').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-value]');
  if (!button) return;
  resolution = button.dataset.value;
  $('resolutionChoices').querySelectorAll('button').forEach(item => item.classList.toggle('active', item === button));
  updateSettings();
});
document.querySelectorAll('.example-chip').forEach(button => button.addEventListener('click', () => {
  promptInput.value = button.dataset.prompt;
  promptInput.dispatchEvent(new Event('input'));
  promptInput.focus();
}));

async function startGeneration() {
  const prompt = promptInput.value.trim();
  const settings = estimate();
  if (!prompt) { showToast('Add a story or scene prompt first.'); promptInput.focus(); return; }
  if (!settings.total) { showToast('Enter a duration greater than zero.'); durationInput.focus(); return; }
  const costText = `$${settings.cost.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})}`;
  if (!window.confirm(`Estimated generation cost: ${costText} USD\n\n${settings.count.toLocaleString()} scenes · ${displayTime(settings.total)} final video\n\nThe estimate can change with provider pricing and taxes. Start generation?`)) return;

  setBusy(true);
  $('renderStatus').hidden = false;
  $('downloadButton').hidden = true;
  $('resultVideo').hidden = true;
  $('resultVideo').removeAttribute('src');
  $('previewTitle').parentElement.hidden = false;
  showPreviewState('Your story is rendering.', 'Scenes are being generated and stitched together.');
  $('progressFill').style.width = '0%';
  $('progressText').textContent = '0%';
  $('statusMessage').textContent = 'Sending your project';
  $('sceneCount').textContent = `0 / ${settings.count.toLocaleString()} scenes`;

  try {
    const response = await fetch('/api/projects', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        prompt,
        duration_seconds: settings.total,
        clip_seconds: Number(clipLength.value),
        resolution,
        aspect_ratio: aspectRatio.value,
      })
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'Could not start this project.');
    activeJob = body.id;
    startPolling(activeJob);
  } catch (error) {
    setBusy(false);
    $('renderStatus').hidden = true;
    showPreviewState('Connection needed.', 'Check the server and provider setup, then try again.');
    showToast(error.message);
  }
}

function startPolling(jobId) {
  if (pollHandle) clearInterval(pollHandle);
  const poll = async () => {
    try {
      const response = await fetch(`/api/projects/${jobId}`);
      const job = await response.json();
      if (!response.ok) throw new Error(job.detail || 'Could not read project status.');
      $('statusMessage').textContent = job.message || 'Working…';
      $('progressFill').style.width = `${job.progress || 0}%`;
      $('progressText').textContent = `${job.progress || 0}%`;
      $('sceneCount').textContent = `${job.completed_scenes || 0} / ${job.total_scenes || 0} scenes`;

      if (job.status === 'completed') {
        clearInterval(pollHandle); pollHandle = null; setBusy(false);
        $('renderStatus').hidden = true;
        $('previewTitle').parentElement.hidden = true;
        const video = $('resultVideo');
        video.src = `${job.video_url}?v=${Date.now()}`;
        video.hidden = false;
        $('downloadButton').href = job.video_url;
        $('downloadButton').hidden = false;
        showToast('Your video is ready.');
      } else if (job.status === 'failed') {
        clearInterval(pollHandle); pollHandle = null; setBusy(false);
        showPreviewState('Render stopped.', 'Fix the issue and start a new project.');
        showToast(job.error || job.message || 'The render failed.');
      }
    } catch (error) {
      showToast(error.message);
    }
  };
  poll();
  pollHandle = setInterval(poll, 2600);
}
$('generateButton').addEventListener('click', startGeneration);

$('settingsButton').addEventListener('click', async () => {
  $('settingsModal').hidden = false;
  const status = $('connectionStatus');
  status.lastElementChild.textContent = 'Checking connection…';
  try {
    const response = await fetch('/api/health');
    const health = await response.json();
    const ready = health.provider_configured && health.ffmpeg_available;
    status.querySelector('.connection-indicator').style.background = ready ? '#84e6ce' : '#e7b276';
    status.lastElementChild.textContent = ready ? 'Provider key and FFmpeg are connected' : (!health.provider_configured ? 'Provider key is not configured yet' : 'FFmpeg is missing');
  } catch {
    status.lastElementChild.textContent = 'App server is not reachable';
  }
});
$('closeModal').addEventListener('click', () => $('settingsModal').hidden = true);
$('settingsModal').addEventListener('click', event => { if (event.target === $('settingsModal')) $('settingsModal').hidden = true; });

updateSettings();
