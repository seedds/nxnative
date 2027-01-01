using System;
using System.Collections.Generic;

namespace Ryujinx.Graphics.Shader.IntermediateRepresentation
{
    class PhiNode : INode
    {
        private Operand _dest;

        public Operand Dest
        {
            get => _dest;
            set => _dest = AssignDest(value);
        }

        public int DestsCount => _dest != null ? 1 : 0;

        public BasicBlock Block { get; }

        private readonly HashSet<BasicBlock> _blocks;

        private class PhiSource
        {
            public BasicBlock Block { get; }
            public Operand Operand { get; set; }

            public PhiSource(BasicBlock block, Operand operand)
            {
                Block = block;
                Operand = operand;
            }
        }

        private readonly List<PhiSource> _sources;

        public int SourcesCount => _sources.Count;

        public PhiNode(BasicBlock block, Operand dest)
        {
            Block = block;
            _blocks = [];

            _sources = [];

            dest.AsgOp = this;

            Dest = dest;
        }

        private Operand AssignDest(Operand dest)
        {
            if (dest != null && dest.Type == OperandType.LocalVariable)
            {
                dest.AsgOp = this;
            }

            return dest;
        }

        public void AddSource(BasicBlock block, Operand operand)
        {
            if (_blocks.Add(block))
            {
                if (operand.Type == OperandType.LocalVariable)
                {
                    operand.UseOps.Add(this);
                }

                _sources.Add(new PhiSource(block, operand));
            }
        }

        public Operand GetDest(int index)
        {
            ArgumentOutOfRangeException.ThrowIfNotEqual(index, 0);

            return _dest;
        }

        public Operand GetSource(int index)
        {
            return _sources[index].Operand;
        }

        public BasicBlock GetBlock(int index)
        {
            return _sources[index].Block;
        }

        public void SetSource(int index, Operand source)
        {
            Operand oldSrc = _sources[index].Operand;

            if (oldSrc != null && oldSrc.Type == OperandType.LocalVariable)
            {
                oldSrc.UseOps.Remove(this);
            }

            if (source.Type == OperandType.LocalVariable)
            {
                source.UseOps.Add(this);
            }

            _sources[index].Operand = source;
        }

        // nxnative: constant-branch pruning removes unreachable predecessors from PhiNodes
        public bool ContainsBlock(BasicBlock block)
        {
            return _blocks.Contains(block);
        }

        public bool RetainBlocks(HashSet<BasicBlock> liveBlocks)
        {
            bool removed = false;
            List<Operand> removedOps = null;

            for (int index = _sources.Count - 1; index >= 0; index--)
            {
                if (!liveBlocks.Contains(_sources[index].Block))
                {
                    Operand oldSrc = _sources[index].Operand;
                    _blocks.Remove(_sources[index].Block);
                    _sources.RemoveAt(index);

                    if (oldSrc != null && oldSrc.Type == OperandType.LocalVariable)
                    {
                        removedOps ??= [];
                        removedOps.Add(oldSrc);
                    }

                    removed = true;
                }
            }

            if (removedOps != null)
            {
                foreach (Operand oldSrc in removedOps)
                {
                    bool stillUsed = false;

                    for (int index = 0; index < _sources.Count; index++)
                    {
                        if (_sources[index].Operand == oldSrc)
                        {
                            stillUsed = true;
                            break;
                        }
                    }

                    if (!stillUsed)
                    {
                        oldSrc.UseOps.Remove(this);
                    }
                }
            }

            return removed;
        }
    }
}
