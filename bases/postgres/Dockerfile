# Un nodo de Postgres de TicketStar: Postgres 17 + el supervisor nodo.py, que decide si
# este nodo es el primario o la réplica (ver nodo.py).
FROM postgres:17-alpine

RUN apk add --no-cache python3
COPY nodo.py /nodo.py

# Postgres no corre como root
USER postgres
ENV PGDATA=/var/lib/postgresql/data/pg
CMD ["python3", "-u", "/nodo.py"]
