"""Fine tune the three ward policies on balanced stress scenarios."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean

from tools.traffic_rollout import run
from ward_patrol.zhongyi import deep


def evaluate(pool, model, name, start, size):
    rows = [r for r,_ in pool.map(run, [(start+i, name, model) for i in range(size)])]
    print(name, start, sum(r["completed"] for r in rows), mean(r["ticks"] for r in rows),
          sum(r["blocked"] for r in rows), flush=True)
    return rows


def rank(rows):
    return (sum(6-r["completed"] for r in rows), sum(r["blocked"] for r in rows),
            sum(r["ticks"] + .05*r["waits"] for r in rows))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--updates", type=int, default=32)
    parser.add_argument("--batch", type=int, default=12)
    parser.add_argument("--eval", type=int, default=24)
    parser.add_argument("--eval-start", type=int, default=3000000)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path, default=deep.ROOT/"traffic")
    args = parser.parse_args()
    if (min(args.batch,args.eval,args.workers) < 1 or args.batch%4 or args.eval%4 or args.updates < 0
            or args.eval_start < 2000000 or args.eval_start%4):
        parser.error("batch and eval must be positive multiples of 4")
    import torch
    from tools.train_deep import Trainer, write
    torch.set_num_threads(1)
    torch.manual_seed(42)
    root = args.output
    root.mkdir(exist_ok=True,parents=True)
    checkpoint = root/"checkpoint.pt"
    previous = deep.load_model(deep.ROOT/"actors.json")
    trainer = Trainer()
    saved = torch.load(checkpoint if args.resume else deep.ROOT/"checkpoint.pt",
                       map_location="cpu",weights_only=True)
    trainer.actors.load_state_dict(saved["actors"])
    trainer.critics.load_state_dict(saved["critics"])
    trainer.optim.load_state_dict(saved["optimizer"])
    history = saved["history"] if args.resume else []
    offset = saved["offset"] if args.resume else 10000
    best = saved.get("best")
    if offset + args.batch*args.updates >= 1500000:
        parser.error("training range would overlap validation seeds")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for i in range(args.updates):
            weights = dict(trainer.export(), version=2)
            runs = []
            for metrics, examples in pool.map(run, [(offset+j,"train",weights) for j in range(args.batch)]):
                runs.append(metrics)
                for head, rows, mask, act, logp, obs, ret in examples:
                    trainer.batch[head].append((torch.tensor(rows,dtype=torch.float32),torch.tensor(mask),
                        torch.tensor(act),torch.tensor(logp),torch.tensor(obs,dtype=torch.float32),torch.tensor(ret)))
            offset += args.batch
            counts = trainer.update()
            stat = dict(update=len(history)+1, episodes=args.batch, samples=counts,
                        **{k:round(mean(r[k] for r in runs),4) for k in ("completed","ticks","reward","waits","blocked","energy")})
            history.append(stat)
            print(stat,flush=True)
            if len(history)%8==0 or i==args.updates-1:
                model = dict(trainer.export(), version=2)
                valid = evaluate(pool,model,"combined",1500000,12)
                stat["validation"] = rank(valid)
                if not best or rank(valid)<best["rank"]:
                    best = dict(model=model, rank=rank(valid), update=len(history))
            torch.save(dict(actors=trainer.actors.state_dict(),critics=trainer.critics.state_dict(),
                            optimizer=trainer.optim.state_dict(),history=history,offset=offset,best=best),
                       root/"checkpoint.tmp")
            (root/"checkpoint.tmp").replace(checkpoint)
            write(root/"progress.json",history)
        if not best:
            parser.error("No validated checkpoint. Run with --updates first.")
        comparison = {}
        for name in ("baseline","previous","dispatch","local","team","combined"):
            model = None if name=="baseline" else previous if name=="previous" else best["model"]
            comparison[name] = evaluate(pool,model,name,args.eval_start,args.eval)
        report = dict(history=history, comparison=comparison, evaluation_seed=args.eval_start,
                      selected=best["update"],pretraining=sum(r["episodes"] for r in previous["report"]["history"]))
        write(root/"actors.json",dict(best["model"],report=report))


if __name__ == "__main__":
    main()
