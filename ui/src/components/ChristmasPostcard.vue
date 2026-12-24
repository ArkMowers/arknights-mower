<script setup>
defineProps({ portrait: { type: String, required: true } })
</script>

<template>
  <div class="christmas-postcard" aria-hidden="true">
    <div class="winter-sky" />
    <div class="winter-valley" />
    <div class="postcard-message">
      <span class="postcard-from">RHODES ISLAND</span>
      <span class="postcard-wish"><span>Merry</span> Christmas</span>
      <span class="postcard-to">圣诞快乐，博士</span>
    </div>
    <div class="postcard-art">
      <img :src="portrait" alt="" draggable="false" />
    </div>
    <div class="winter-snow" />
  </div>
</template>

<style scoped>
.christmas-postcard {
  --winter-sky: #c6e0dc;
  --winter-horizon: #fff0d7;
  --winter-glow: #fff8e9;
  --winter-ink: #114f44;
  --winter-gold: #926329;
  --winter-ribbon: #a73239;
  container: postcard / size;
  overflow: hidden;
  position: absolute;
  inset: 0;
  pointer-events: none;
  background:
    radial-gradient(ellipse 54% 68% at 27% 39%, var(--winter-glow) 15%, transparent),
    radial-gradient(ellipse 45% 60% at 83% 46%, var(--winter-horizon), transparent),
    linear-gradient(170deg, var(--winter-sky) 1%, var(--winter-horizon) 69%, var(--winter-sky));
}
:global(html[data-mower-theme='dark'] .christmas-postcard) {
  --winter-sky: #071d2b;
  --winter-horizon: #24585b;
  --winter-glow: #12393f;
  --winter-ink: #fff1ce;
  --winter-gold: #f1cd8e;
  --winter-ribbon: #ffb599;
}
.winter-sky,
.winter-valley,
.winter-snow {
  position: absolute;
  inset: 0;
}
.winter-sky {
  background: url('../assets/christmas/starlight.svg') center / min(50cqw, 620px) auto;
  mask-image: radial-gradient(ellipse 27% 36% at 26% 40%, transparent 48%, #000);
}
.winter-valley {
  top: auto;
  height: min(40cqh, 24cqw);
  background: url('../assets/christmas/snowline.svg') center bottom / cover no-repeat;
  mask-image: linear-gradient(transparent, #000 48%);
}
:global(html[data-mower-theme='dark'] .christmas-postcard .winter-valley) {
  background-image: url('../assets/christmas/snowline.svg#night');
}
.postcard-message {
  position: absolute;
  top: 40%;
  left: 25%;
  transform: translate(-50%, -50%);
  display: grid;
  justify-items: center;
  gap: min(3.3cqh, 2cqw);
  text-align: center;
  white-space: nowrap;
  color: var(--winter-ink);
}
.postcard-from {
  font:
    600 clamp(10px, 1.12cqw, 18px) / 1.3 Georgia,
    'Times New Roman',
    serif;
  letter-spacing: 0.32em;
  color: var(--winter-gold);
  display: flex;
  align-items: center;
  gap: 12px;
}
.postcard-from::before,
.postcard-from::after {
  content: '';
  height: 1px;
  width: 3.4cqw;
  background: linear-gradient(90deg, transparent, currentColor);
}
.postcard-from::after {
  transform: scaleX(-1);
}
.postcard-wish {
  position: relative;
  font:
    italic min(8.05cqw, 14.5cqh) / 0.98 Georgia,
    'Times New Roman',
    serif;
  letter-spacing: -0.045em;
}
.postcard-wish::before {
  content: '';
  position: absolute;
  left: -0.3em;
  bottom: 0.74em;
  width: 1.06em;
  aspect-ratio: 4 / 3;
  background: var(--christmas-hat);
  transform: rotate(-20deg);
  transform-origin: 61% 88%;
  filter: drop-shadow(0 0.03em 0.03em #4d171833);
}
.postcard-wish span {
  display: block;
  color: var(--winter-ribbon);
  font-size: 0.82em;
}
.postcard-to {
  color: var(--winter-ribbon);
  font:
    600 clamp(14px, 1.72cqw, 32px) / 1.5 'Songti SC',
    'STSong',
    'SimSun',
    serif;
  letter-spacing: 0.35em;
  padding-left: 0.35em;
}
.postcard-art {
  position: absolute;
  left: 72%;
  top: 44%;
  width: min(66cqw, 83cqh, 96cqh - 100px);
  aspect-ratio: 1;
  transform: translate(-50%, -50%);
  background: radial-gradient(ellipse closest-side, #ffdaa187, transparent);
}
.postcard-art::before,
.postcard-art::after {
  content: '';
  position: absolute;
  inset: 10.5%;
  border-radius: 50%;
  border: 1px solid var(--winter-gold);
  opacity: 0.45;
}
.postcard-art::after {
  inset: 9%;
  border-style: dashed;
  opacity: 0.36;
}
.postcard-art img {
  position: relative;
  z-index: 1;
  width: 100%;
  height: 100%;
}

.winter-snow {
  inset: -240px -40px 0;
  background:
    radial-gradient(circle at 10px 50px, #fff 1px, transparent 2px),
    radial-gradient(circle at 105px 177px, #fff9 1px, transparent 3px),
    radial-gradient(circle at 218px 127px, #fff8 1px, transparent 2px),
    radial-gradient(circle at 157px 61px, #fffe 1px, transparent 2.5px),
    radial-gradient(circle at 41px 225px, #fffb 2px, transparent 4px);
  background-size: 240px 240px;
  opacity: 0.78;
}
@media (prefers-reduced-motion: no-preference) {
  .winter-sky {
    animation: winter-starlight 4.8s ease-in-out infinite alternate;
  }
  .winter-snow {
    animation: winter-snowfall 14s linear infinite;
  }
}
@keyframes winter-starlight {
  from {
    opacity: 0.64;
  }
  to {
    opacity: 1;
  }
}
@keyframes winter-snowfall {
  50% {
    transform: translate(-35px, 120px);
  }
  to {
    transform: translateY(240px);
  }
}

@container postcard (aspect-ratio < 1/1) {
  .postcard-art {
    left: 50%;
    top: 53%;
    width: min(113cqw, 59cqh, 94cqh - 196px);
  }
  .postcard-message {
    top: 14%;
    left: 50%;
    gap: 1.4cqh;
  }
  .postcard-wish {
    font-size: min(10cqw, 7.2cqh);
    line-height: 1.04;
  }
  .postcard-wish span {
    display: inline;
    font-size: 1em;
  }
  .postcard-to {
    font-size: clamp(13px, 3.6cqw, 20px);
  }
  .winter-valley {
    height: 27cqh;
    background-size: auto 100%;
    background-position: 14% bottom;
  }
  .winter-sky {
    background-size: 380px auto;
    mask-image: linear-gradient(transparent 8%, #000 34%);
  }
}
@container postcard (height < 370px) and (aspect-ratio >= 1/1) {
  .postcard-from {
    display: none;
  }
  .postcard-art {
    top: 37%;
    width: min(66cqw, 66cqh);
  }
  .postcard-message {
    top: 36%;
  }
}
@container postcard (height < 370px) and (aspect-ratio < 1/1) {
  .postcard-from,
  .postcard-art {
    display: none;
  }
  .postcard-message {
    top: 35%;
  }
  .postcard-wish {
    font-size: 11cqw;
  }
}
</style>
