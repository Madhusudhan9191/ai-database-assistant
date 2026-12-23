from collections import deque
from typing import List, Dict, Tuple, Optional, Set
from pydantic import BaseModel, Field


class Edge(BaseModel):
    source_table: str
    source_column: str
    target_table: str
    target_column: str

    def to_join_clause(self) -> str:
        return f"{self.source_table}.{self.source_column} = {self.target_table}.{self.target_column}"


class Node(BaseModel):
    table_name: str
    columns: List[str] = Field(default_factory=list)
    edges: List[Edge] = Field(default_factory=list)


class JoinGraph:
    """Generic multi-database Foreign Key Join Graph with BFS shortest-path resolution."""

    def __init__(self):
        self.nodes: Dict[str, Node] = {}
        self.adj_list: Dict[str, List[Tuple[str, Edge]]] = {}

    def add_node(self, table_name: str, columns: Optional[List[str]] = None):
        t_name = table_name.lower()
        if t_name not in self.nodes:
            self.nodes[t_name] = Node(table_name=t_name, columns=columns or [])
            self.adj_list[t_name] = []

    def add_edge(self, source_table: str, source_column: str, target_table: str, target_column: str):
        src = source_table.lower()
        tgt = target_table.lower()
        src_col = source_column.lower()
        tgt_col = target_column.lower()

        self.add_node(src)
        self.add_node(tgt)

        forward_edge = Edge(
            source_table=src,
            source_column=src_col,
            target_table=tgt,
            target_column=tgt_col
        )
        backward_edge = Edge(
            source_table=tgt,
            source_column=tgt_col,
            target_table=src,
            target_column=src_col
        )

        self.nodes[src].edges.append(forward_edge)
        self.nodes[tgt].edges.append(backward_edge)

        self.adj_list[src].append((tgt, forward_edge))
        self.adj_list[tgt].append((src, backward_edge))

    def find_shortest_path(self, start_table: str, end_table: str) -> List[Edge]:
        """BFS algorithm to find the shortest foreign key join path between two tables."""
        start = start_table.lower()
        end = end_table.lower()

        if start not in self.nodes or end not in self.nodes:
            return []
        if start == end:
            return []

        queue = deque([(start, [])])
        visited: Set[str] = {start}

        while queue:
            current, path = queue.popleft()

            if current == end:
                return path

            for neighbor, edge in self.adj_list.get(current, []):
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [edge]))

        return []

    def resolve_join_path_for_tables(self, tables: List[str]) -> List[Edge]:
        """Resolves the minimum connected join tree for a set of target tables.
        For example, given ['payments', 'properties'], finds the path:
        payments -> tenants -> rooms -> properties.
        """
        if not tables:
            return []

        clean_tables = [t.lower() for t in tables if t.lower() in self.nodes]
        if len(clean_tables) <= 1:
            return []

        resolved_edges: List[Edge] = []
        seen_edge_signatures: Set[str] = set()

        # Connect consecutive tables in order or connect all to primary anchor table
        anchor = clean_tables[0]
        for target in clean_tables[1:]:
            path = self.find_shortest_path(anchor, target)
            for edge in path:
                sig = f"{edge.source_table}.{edge.source_column}={edge.target_table}.{edge.target_column}"
                rev_sig = f"{edge.target_table}.{edge.target_column}={edge.source_table}.{edge.source_column}"
                if sig not in seen_edge_signatures and rev_sig not in seen_edge_signatures:
                    seen_edge_signatures.add(sig)
                    resolved_edges.append(edge)
            anchor = target

        return resolved_edges


def build_default_join_graph() -> JoinGraph:
    """Pre-configures standard join relationships for property management schema as default baseline."""
    graph = JoinGraph()
    # owners <-> properties
    graph.add_edge("properties", "owner_id", "owners", "owner_id")
    # properties <-> rooms
    graph.add_edge("rooms", "property_id", "properties", "property_id")
    # rooms <-> tenants
    graph.add_edge("tenants", "room_id", "rooms", "room_id")
    # tenants <-> payments
    graph.add_edge("payments", "tenant_id", "tenants", "tenant_id")
    # properties <-> expenses
    graph.add_edge("expenses", "property_id", "properties", "property_id")
    # rooms <-> maintenance_requests
    graph.add_edge("maintenance_requests", "room_id", "rooms", "room_id")
    # tenants <-> maintenance_requests
    graph.add_edge("maintenance_requests", "tenant_id", "tenants", "tenant_id")
    return graph
