"""Train masked dispatch PPO, local PPO and shared-actor centralized-critic MAPPO."""
import argparse
import json
import random
from pathlib import Path
from statistics import mean

import torch
from torch import nn
from torch.distributions import Categorical

from tools.ward_env import episode
from ward_patrol.zhongyi import deep


def network(inputs):
    return nn.Sequential(nn.Linear(inputs, deep.HIDDEN), nn.Tanh(), nn.Linear(deep.HIDDEN, 1, bias=False))


def global_state(sim):
    # The shared team critic sees all three vehicles, the lift and global task progress.
    s = sim.state
    obs = [s["tick"]/320, len(s["blocks"]), len(sim.jobs())/3]
    for r in s["robots"]:
        level, x, y = r["point"]
        obs.extend([level/4, x/30, y/30, r["battery"]/100, min(r["wait"]/12, 1.),
                    float(bool(r["lift"])), len(r["path"])/80])
    lift = next(iter(s["lifts"].values()))
    return obs + [lift["floor"]/4, len(lift["queue"])/3, lift["remaining"]/20]


def distribution(actor, rows, mask):
    scores = actor(rows).squeeze(-1)
    return Categorical(logits=scores.masked_fill(~mask, -torch.inf))


class Trainer:
    def __init__(self):
        self.actors = nn.ModuleDict({h: network(deep.DIM) for h in deep.HEADS})
        self.critics = nn.ModuleDict({h: network(27 if h == "team" else deep.DIM) for h in deep.HEADS})
        self.optim = torch.optim.Adam([*self.actors.parameters(), *self.critics.parameters()], lr=.003)
        self.batch = {h: [] for h in deep.HEADS}

    @torch.no_grad()
    def sample(self, sim, head, rows, mask, robot):
        x = torch.tensor(rows, dtype=torch.float32)
        valid = torch.tensor(mask, dtype=torch.bool)
        policy = distribution(self.actors[head], x, valid)
        action = policy.sample()
        obs = torch.tensor(global_state(sim), dtype=torch.float32) if head == "team" else x[valid].mean(0)
        self.trajectory.append((sim.state["tick"]-1, head, x, valid, action, policy.log_prob(action), obs))
        return action.item()

    def collect(self, seed):
        self.trajectory = []
        metrics, rewards = episode(seed, deep.Controller(None, sampler=self.sample))
        returns = [0.]*(len(rewards)+1)
        for t in reversed(range(len(rewards))):
            returns[t] = rewards[t] + .993*returns[t+1]
        for t, head, *sample in self.trajectory:
            self.batch[head].append((*sample, torch.tensor(returns[t]/10.)))
        return metrics

    def update(self):
        counts = {}
        for h, examples in self.batch.items():
            counts[h] = len(examples)
            if len(examples) < 2:
                examples.clear()
                continue
            rows, mask, act, old, obs, returns = map(torch.stack, zip(*examples))
            critic, actor = self.critics[h], self.actors[h]
            advantage = returns - critic(obs).detach().flatten()
            advantage = (advantage-advantage.mean())/(advantage.std()+1e-6)
            for _ in range(5):
                policy = distribution(actor, rows, mask)
                ratio = (policy.log_prob(act)-old).exp()
                gain = torch.minimum(ratio*advantage, ratio.clamp(.8, 1.2)*advantage)
                loss = -gain.mean() + .5*(critic(obs).flatten()-returns).square().mean() - .01*policy.entropy().mean()
                self.optim.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_([*actor.parameters(), *critic.parameters()], .5, error_if_nonfinite=True)
                self.optim.step()
            examples.clear()
        return counts

    def export(self):
        return dict(version=1, **{h:[net[0].weight.tolist(), net[0].bias.tolist(), net[2].weight[0].tolist()]
                                  for h, net in self.actors.items()})


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--updates", type=int, default=10)
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--eval", type=int, default=4)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path, default=deep.ROOT)
    args = parser.parse_args()
    if min(args.batch, args.eval) < 1 or args.updates < 0 or (not args.resume and not args.updates):
        parser.error("positive batch, updates and evaluation counts required")
    torch.set_num_threads(1)
    torch.manual_seed(args.seed)
    random.seed(args.seed)
    root = args.output
    root.mkdir(parents=True, exist_ok=True)
    checkpoint = root/"checkpoint.pt"
    trainer = Trainer()
    history = []
    offset = args.seed
    if args.resume:
        saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
        trainer.actors.load_state_dict(saved["actors"])
        trainer.critics.load_state_dict(saved["critics"])
        trainer.optim.load_state_dict(saved["optimizer"])
        torch.set_rng_state(saved["rng"])
        history, offset = saved["history"], saved["offset"]
    for _ in range(args.updates):
        runs = [trainer.collect(offset+i) for i in range(args.batch)]
        offset += args.batch
        counts = trainer.update()
        stat = dict(update=len(history)+1, episodes=args.batch, samples=counts,
                    **{key:round(mean(r[key] for r in runs), 4) for key in ("reward","completed","ticks","blocked","energy","waits")})
        history.append(stat)
        print(stat, flush=True)
        torch.save(dict(actors=trainer.actors.state_dict(), critics=trainer.critics.state_dict(),
                        optimizer=trainer.optim.state_dict(), history=history, offset=offset,
                        rng=torch.get_rng_state()), checkpoint.with_suffix(".tmp"))
        checkpoint.with_suffix(".tmp").replace(checkpoint)
        write(root/"progress.json", history)
    model = trainer.export()
    comparison = {}
    for name, heads in [("baseline", ()), ("dispatch", ("dispatch",)), ("local", ("local",)),
                        ("team", ("team",)), ("combined", deep.HEADS)]:
        controller = deep.Controller(model, heads) if heads else None
        runs = [episode(1000000+i, controller)[0] for i in range(args.eval)]
        comparison[name] = runs
        print(name, sum(r["completed"] for r in runs), mean(r["ticks"] for r in runs), flush=True)
    model["report"] = dict(history=history, comparison=comparison, evaluation_seed=1000000)
    write(root/"actors.json", model)


if __name__ == "__main__":
    main()
